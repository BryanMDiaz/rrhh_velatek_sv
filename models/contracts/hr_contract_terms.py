from calendar import monthrange
from datetime import timedelta

from odoo import _, api, fields, models
from odoo.exceptions import ValidationError

from ..payroll.hr_sv_minimum_wage import FREQUENCY_FACTORS

from ...compatibility import CONTRACT_MODEL, CONTRACT_START, CONTRACT_END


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
    _inherit = ['rrhh.velatek.company.scope']
    _check_company_auto = True
    _description = 'Condiciones de contrato por vigencia'
    _order = 'effective_from desc, id desc'

    contract_id = fields.Many2one(CONTRACT_MODEL, required=True, ondelete='cascade', index=True, check_company=True)
    employee_id = fields.Many2one(related='contract_id.employee_id', store=True, index=True)
    company_id = fields.Many2one(related='contract_id.company_id', store=True, index=True)
    currency_id = fields.Many2one(related='company_id.currency_id')
    effective_from = fields.Date(string='Vigente desde', required=True)
    wage = fields.Monetary(string='Salario mensual', required=True)
    calendar_id = fields.Many2one(
        'resource.calendar', string='Horario de trabajo', required=True, check_company=True,
        help='Seleccione un horario nuevo para cambios de jornada. Conserve el horario anterior para los períodos históricos.',
    )
    hours_per_day = fields.Float(string='Horas ordinarias por día', readonly=True)
    reason = fields.Char(string='Motivo del cambio', required=True)
    document_id = fields.Many2one('hr.contract.generated.document', string='Documento contractual', ondelete='restrict', check_company=True)

    _sql_constraints = [
        ('contract_effective_date_unique', 'unique(contract_id, effective_from)', 'Ya existe un cambio para esa fecha.'),
    ]

    def _check_unlocked(self, *, lock=True):
        if lock:
            self.contract_id._velatek_lock_payroll_inputs()
        for terms in self:
            contract = terms.contract_id
            next_term = contract.velatek_terms_ids.filtered(
                lambda row: row.effective_from > terms.effective_from
            )[-1:]
            last_affected = contract[CONTRACT_END]
            if next_term:
                last_affected = fields.Date.subtract(next_term.effective_from, days=1)
            contract._velatek_check_payroll_history(terms.effective_from, last_affected)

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
        contracts = self.env[CONTRACT_MODEL].browse([
            values.get('contract_id') or self.env.context.get('default_contract_id')
            for values in vals_list
            if values.get('contract_id') or self.env.context.get('default_contract_id')
        ])
        contracts._velatek_lock_payroll_inputs()
        records = super().create(vals_list)
        records._check_unlocked(lock=False)
        return records

    def write(self, vals):
        financial = {'contract_id', 'effective_from', 'wage', 'calendar_id', 'hours_per_day'}
        if (financial | {'reason', 'document_id'}) & vals.keys() and self.filtered(
            lambda term: term.document_id.state == 'signed'
        ):
            raise ValidationError(_('Conserve la vigencia respaldada por una adenda firmada.'))
        if financial.intersection(vals):
            contracts = self.contract_id | self.env[CONTRACT_MODEL].browse(vals.get('contract_id') or [])
            contracts._velatek_lock_payroll_inputs()
            self._check_unlocked(lock=False)
            vals = dict(vals)
            vals.pop('hours_per_day', None)
            if 'calendar_id' in vals:
                vals['hours_per_day'] = self.env['resource.calendar'].browse(vals['calendar_id']).hours_per_day
            result = super().write(vals)
            self._check_unlocked(lock=False)
            return result
        return super().write(vals)

    @api.ondelete(at_uninstall=False)
    def _unlink_except_locked(self):
        if self.filtered(lambda term: term.document_id.state == 'signed'):
            raise ValidationError(_('Conserve la vigencia respaldada por una adenda firmada.'))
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

    def _velatek_lock_payroll_inputs(self):
        if self:
            self.flush_recordset(['write_date'])
            self.env.cr.execute(
                'SELECT id FROM hr_contract WHERE id IN %s ORDER BY id FOR UPDATE', (tuple(self.ids),),
            )
            # A writer with an older REPEATABLE READ snapshot must retry.
            self.env.cr.execute(
                'UPDATE hr_contract SET write_date = write_date WHERE id IN %s', (tuple(self.ids),),
            )

    def _velatek_check_payroll_history(self, first, last=False):
        self.ensure_one()
        for model in ('hr.prepayroll', 'hr.payroll'):
            domain = [
                ('line_ids.contract_id', '=', self.id), ('date_end', '>=', first),
                ('is_test', '=', False), ('state', 'in', ('validated', 'closed')),
            ]
            if last:
                domain.append(('date_start', '<=', last))
            if self.env[model].sudo().search_count(domain, limit=1):
                raise ValidationError(_('El cambio afectaría un período oficial validado o cerrado.'))

    def _velatek_terms_on(self, date):
        self.ensure_one()
        date = fields.Date.to_date(date) or fields.Date.context_today(self)
        term = self.velatek_terms_ids.filtered(lambda item: item.effective_from <= date)[:1]
        if term:
            return term.wage, term.calendar_id, term.hours_per_day
        calendar = self.resource_calendar_id
        return self.wage, calendar, calendar.hours_per_day or 8.0

    def _velatek_term_ranges(self, start, end):
        self.ensure_one()
        dates = set(self.velatek_terms_ids.mapped('effective_from'))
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
