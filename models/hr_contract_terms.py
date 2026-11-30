from calendar import monthrange
from datetime import timedelta

from odoo import _, api, fields, models
from odoo.exceptions import ValidationError

from .hr_sv_minimum_wage import FREQUENCY_FACTORS

from ..compatibility import ODOO_19, CONTRACT_MODEL, CONTRACT_START, CONTRACT_END


def check_payroll_period(start, end, frequency):
    if frequency in ('weekly', 'fourteen_days'):
        days = 7 if frequency == 'weekly' else 14
        if (end - start).days + 1 != days:
            raise ValidationError(_('El período de pago debe abarcar exactamente %s días.', days))
    elif frequency in ('biweekly', 'monthly'):
        month_end = start.replace(day=monthrange(start.year, start.month)[1])
        if frequency == 'monthly':
            if start.day != 1 or end != month_end:
                raise ValidationError(_('Indique el mes completo, del día 1 al último día del mes.'))
        elif (start.day, end) not in ((1, start.replace(day=15)), (16, month_end)):
            raise ValidationError(_('Indique la quincena completa del 1 al 15 o del 16 al último día del mismo mes.'))


class HrContractTerms(models.Model):
    _name = 'hr.contract.terms'
    _description = 'Condiciones de contrato por vigencia'
    _order = 'effective_from desc, id desc'
    _check_company_auto = True

    contract_id = fields.Many2one(CONTRACT_MODEL, required=True, ondelete='cascade', index=True)
    company_id = fields.Many2one(related='contract_id.company_id', store=True)
    currency_id = fields.Many2one(related='company_id.currency_id')
    effective_from = fields.Date(string='Vigente desde', required=True)
    wage = fields.Monetary(string='Salario mensual', required=True)
    calendar_id = fields.Many2one(
        'resource.calendar', string='Horario de trabajo', required=True, check_company=True,
        help='Seleccione un horario nuevo para cambios de jornada. Conserve el horario anterior para los períodos históricos.',
    )
    hours_per_day = fields.Float(string='Horas ordinarias por día', readonly=True)
    reason = fields.Char(string='Motivo del cambio', required=True)
    document_id = fields.Many2one('hr.contract.generated.document', string='Documento contractual', ondelete='restrict')

    if ODOO_19:
        _contract_effective_date_unique = models.Constraint(
            'unique(contract_id, effective_from)',
            'Ya existe un cambio para esa fecha.',
        )
    else:
        _sql_constraints = [
            ('contract_effective_date_unique', 'unique(contract_id, effective_from)', 'Ya existe un cambio para esa fecha.'),
        ]

    def _check_unlocked(self):
        for terms in self:
            for model, path in (('hr.prepayroll', 'line_ids.contract_id'), ('hr.payroll', 'line_ids.contract_id')):
                if self.env[model].sudo().search_count([
                    (path, '=', terms.contract_id.id),
                    ('date_end', '>=', terms.effective_from),
                    ('is_test', '=', False),
                    ('state', 'in', ('validated', 'closed')),
                ], limit=1):
                    raise ValidationError(_('El cambio afectaría un período oficial validado o cerrado.'))

    @api.constrains('effective_from', 'contract_id', 'wage', 'calendar_id', 'document_id')
    def _check_contract_terms(self):
        for terms in self:
            contract = terms.contract_id
            if (not contract[CONTRACT_START] or terms.effective_from < contract[CONTRACT_START]
                    or (contract[CONTRACT_END] and terms.effective_from > contract[CONTRACT_END])):
                raise ValidationError(_('La fecha de vigencia debe estar dentro del contrato.'))
            if terms.wage < 0 or (not terms.wage and contract.velatek_remuneration_mode in ('fixed', 'mixed')):
                raise ValidationError(_('El salario de la vigencia debe ser válido para la modalidad de remuneración.'))
            if terms.document_id and terms.document_id.contract_id != contract:
                raise ValidationError(_('El documento de respaldo debe pertenecer al mismo contrato.'))
            if terms.hours_per_day <= 0:
                raise ValidationError(_('El horario debe tener horas ordinarias por día.'))
            if (contract._check_minimum_wage_enabled(terms.effective_from)
                    and not contract._minimum_wage_requires_review(contract.velatek_payment_frequency)):
                rate = self.env['hr.sv.minimum.wage']._rates_for_period(
                    contract._minimum_wage_sector(), terms.effective_from, terms.effective_from,
                )
                amount = contract._minimum_wage_in_company_currency(rate.monthly_amount, terms.effective_from)
                if terms.currency_id.compare_amounts(terms.wage, amount) < 0:
                    raise ValidationError(_('El salario de la vigencia es inferior al mínimo aplicable.'))

    @api.model
    def default_get(self, fields_list):
        values = super().default_get(fields_list)
        if 'hours_per_day' in fields_list and values.get('calendar_id'):
            values['hours_per_day'] = self.env['resource.calendar'].browse(values['calendar_id']).hours_per_day
        return values

    @api.onchange('calendar_id')
    def _onchange_calendar_hours_per_day(self):
        self.hours_per_day = self.calendar_id.hours_per_day or 0.0

    @api.model_create_multi
    def create(self, vals_list):
        for values in vals_list:
            values['hours_per_day'] = self.env['resource.calendar'].browse(values.get('calendar_id') or self.env.context.get('default_calendar_id')).hours_per_day
        records = super().create(vals_list)
        records._check_unlocked()
        return records

    def write(self, vals):
        financial = {'contract_id', 'effective_from', 'wage', 'calendar_id', 'hours_per_day'}
        if financial.intersection(vals):
            self._check_unlocked()
            vals = dict(vals)
            vals.pop('hours_per_day', None)
            if 'calendar_id' in vals:
                vals['hours_per_day'] = self.env['resource.calendar'].browse(vals['calendar_id']).hours_per_day
            result = super().write(vals)
            self._check_unlocked()
            return result
        return super().write(vals)

    @api.ondelete(at_uninstall=False)
    def _unlink_except_locked(self):
        self._check_unlocked()


class HrContractDatedTerms(models.Model):
    _inherit = CONTRACT_MODEL

    velatek_terms_ids = fields.One2many('hr.contract.terms', 'contract_id', string='Cambios de salario y jornada', copy=False)
    velatek_current_wage = fields.Monetary(string='Salario vigente', compute='_compute_velatek_current_terms')
    velatek_current_calendar_id = fields.Many2one('resource.calendar', string='Horario vigente', compute='_compute_velatek_current_terms')

    @api.depends('wage', 'resource_calendar_id', 'velatek_terms_ids.effective_from', 'velatek_terms_ids.wage', 'velatek_terms_ids.calendar_id')
    def _compute_velatek_current_terms(self):
        today = fields.Date.context_today(self)
        for contract in self:
            wage, calendar, _hours = contract._velatek_terms_on(today)
            contract.velatek_current_wage = wage
            contract.velatek_current_calendar_id = calendar

    def write(self, vals):
        for contract in self.filtered('velatek_terms_ids'):
            calendar = contract.resource_calendar_id
            if (('wage' in vals and vals['wage'] != contract.wage)
                    or ('resource_calendar_id' in vals and vals['resource_calendar_id'] != calendar.id)):
                raise ValidationError(_('Registre el nuevo salario u horario en Cambios de salario y jornada, con su fecha de vigencia.'))
        return super().write(vals)

    def _velatek_native_versions(self):
        self.ensure_one()
        if not ODOO_19 or not self.employee_id or not self[CONTRACT_START]:
            return self
        return self.employee_id.version_ids.filtered(
            lambda version: version.active and version[CONTRACT_START] == self[CONTRACT_START]
        ).sorted('date_version', reverse=True)

    def _velatek_terms_on(self, date):
        self.ensure_one()
        date = fields.Date.to_date(date) or fields.Date.context_today(self)
        term = self.velatek_terms_ids.filtered(lambda item: item.effective_from <= date)[:1]
        version = self._velatek_native_versions().filtered(lambda row: ODOO_19 and row.date_version and row.date_version <= date)[:1]
        if term and (not version or term.effective_from >= version.date_version):
            return term.wage, term.calendar_id, term.hours_per_day
        version = version or self
        calendar = version.resource_calendar_id
        return version.wage, calendar, calendar.hours_per_day or 8.0

    def _velatek_term_ranges(self, start, end):
        self.ensure_one()
        dates = set(self.velatek_terms_ids.mapped('effective_from'))
        if ODOO_19:
            dates.update(self._velatek_native_versions().mapped('date_version'))
        boundaries = sorted(day for day in dates if day and start < day <= end)
        return zip([start, *boundaries], [*(date - timedelta(days=1) for date in boundaries), end])

    def _velatek_wage_for_period(self, start, end, frequency):
        self.ensure_one()
        period_length = (end - start).days + 1
        first = max(start, self[CONTRACT_START] or start)
        last = min(end, self[CONTRACT_END] or end)
        wage = self._velatek_terms_on(last)[0]
        if first > last or period_length <= 0:
            return wage, 0.0
        weighted_wage = sum(
            self._velatek_terms_on(segment_start)[0] * ((segment_end - segment_start).days + 1)
            for segment_start, segment_end in self._velatek_term_ranges(first, last)
        )
        factor = FREQUENCY_FACTORS.get(frequency, period_length / 30.0)
        return wage, self.company_id.currency_id.round(weighted_wage * factor / period_length)
