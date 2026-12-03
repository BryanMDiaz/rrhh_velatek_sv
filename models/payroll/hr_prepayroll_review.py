from collections import defaultdict
from datetime import datetime, time, timedelta

import pytz

from odoo import _, api, fields, models
from odoo.exceptions import ValidationError

from ..operational_security import USER, require_group


class HrPrepayrollReview(models.Model):
    _inherit = 'hr.prepayroll'

    review_notice = fields.Char(string='Revisión de preplanilla', compute='_compute_review_notice')

    @api.depends('line_ids', 'line_ids.review_warning')
    def _compute_review_notice(self):
        for period in self:
            count = len(period.line_ids.filtered('review_warning'))
            period.review_notice = (
                _('No hay empleados cargados para revisar el período.') if not period.line_ids
                else _('Hay %s líneas con observaciones. Consulte la pestaña Revisión.', count) if count
                else False
            )

    @api.model_create_multi
    def create(self, vals_list):
        periods = super().create(vals_list)
        if self.env.context.get('velatek_prepare_on_save'):
            periods.filtered(lambda period: period.state == 'draft').action_reload_sources()
        return periods

    def write(self, vals):
        result = super().write(vals)
        if self.env.context.get('velatek_prepare_on_save') and {
            'company_id', 'date_start', 'date_end', 'payment_frequency', 'prepayroll_type',
        } & vals.keys():
            self.filtered(lambda period: period.state == 'draft').action_reload_sources()
        return result

    def action_reload_sources(self):
        for period in self:
            require_group(period, USER)
            if period.state not in ('draft', 'loaded'):
                raise ValidationError(_('Solo puede recalcular preplanillas en preparación.'))
            period._check_dates()
            period._lock_recalculation()
            period._sync_eligible_lines()
            period._recalculate_lines(period.line_ids)

    def _recalculate_lines(self, lines):
        super()._recalculate_lines(lines)
        if lines:
            self._refresh_review_snapshot(lines)

    def _attendance_totals(self, lines):
        scope = {}
        for line in lines:
            start = max(self.date_start, line.contract_id.date_start)
            end = min(self.date_end, line.contract_id.date_end or self.date_end)
            if start > end:
                continue
            calendar = line.contract_id._velatek_terms_on(start)[1]
            timezone = pytz.timezone(calendar.tz or line.employee_id.tz or 'UTC')

            def midnight(day):
                return timezone.localize(datetime.combine(day, time.min)).astimezone(pytz.UTC).replace(tzinfo=None)

            boundaries = [(day, midnight(day), midnight(day + timedelta(days=1)))
                          for day in (start + timedelta(days=offset) for offset in range((end - start).days + 1))]
            scope[line.id] = boundaries
        if not scope:
            return {}

        first = min(days[0][1] for days in scope.values())
        last = max(days[-1][2] for days in scope.values())
        # Only aggregate punches for employees tied to the authorized period.
        punches = self.env['hr.attendance'].sudo().search([
            ('employee_id', 'in', lines.employee_id.ids), ('employee_id.company_id', '=', self.company_id.id),
            ('check_in', '<', last), '|', ('check_out', '=', False), ('check_out', '>', first),
        ]).grouped('employee_id')
        totals = {}
        for line in lines:
            days = set()
            hours = 0.0
            unclosed = False
            boundaries = scope.get(line.id)
            if not boundaries:
                continue
            for punch in punches.get(line.employee_id.sudo(), ()):
                if not punch.check_out:
                    unclosed |= punch.check_in < boundaries[-1][2]
                    continue
                for day, start, end in boundaries:
                    if punch.check_in < end and punch.check_out > start:
                        portion = punch._get_worked_hours_in_range(start, end)
                        if portion > 0:
                            days.add(day)
                            hours += portion
            totals[line.id] = (len(days), round(hours, 4), unclosed)
        return totals

    def _refresh_review_snapshot(self, lines):
        attendance = self._attendance_totals(lines)
        vacations = self.env['hr.sv.benefit'].sudo().search([
            ('kind', '=', 'vacation'), ('contract_id', 'in', lines.contract_id.ids),
            ('company_id', '=', self.company_id.id), ('paid_by_id', '!=', False),
            ('payment_date', '>=', self.date_start), ('payment_date', '<=', self.date_end),
        ]).grouped('contract_id')
        pending_domain = [term for term in self._period_incident_domain(lines.employee_id, lines.contract_id)
                          if isinstance(term, str) or term[0] != 'state']
        pending = self.env['hr.employee.incident'].search([
            *pending_domain, ('state', '=', 'to_approve'),
        ]).grouped('contract_id')

        payroll_model = self.env['hr.payroll']
        previous = payroll_model.search([
            ('company_id', '=', self.company_id.id), ('payroll_type', '=', self.prepayroll_type),
            ('payment_frequency', '=', self.payment_frequency), ('state', '=', 'closed'),
            ('is_test', '=', False), ('date_end', '<', self.date_start),
        ], order='date_end desc, id desc', limit=1)
        previous_totals = {
            employee.id: sum(rows.mapped('net_before_advance'))
            for employee, rows in previous.line_ids.grouped('employee_id').items()
        }
        preview = payroll_model.new({
            'company_id': self.company_id.id, 'name': _('Estimación de preplanilla'),
            'date_start': self.date_start, 'date_end': self.date_end,
            'payment_frequency': self.payment_frequency, 'payroll_type': self.prepayroll_type,
            'is_test': True,
        })
        estimates = {}
        employee_totals = defaultdict(float)
        incomplete_employees = set()
        for line in lines:
            worked_days, worked_hours, unclosed = attendance.get(line.id, (0, 0.0, False))
            vacation = vacations.get(line.contract_id.sudo(), self.env['hr.sv.benefit'])
            warnings = []
            if not line.contract_id._velatek_terms_on(self.date_end)[1]:
                warnings.append(_('Contrato sin horario.'))
            if not line.days_to_pay:
                warnings.append(_('Contrato fuera del período.'))
            if unclosed:
                warnings.append(_('Hay marcaciones sin salida.'))
            if not worked_days and self.prepayroll_type == 'regular':
                warnings.append(_('Sin asistencias cerradas en el período.'))
            if pending.get(line.contract_id):
                warnings.append(_('Hay incidencias pendientes de aprobación.'))
            values = {
                'worked_days_snapshot': worked_days, 'worked_hours_snapshot': worked_hours,
                'vacation_days_snapshot': sum(vacation.mapped('vacation_days_requested')),
                'vacation_paid_snapshot': sum(vacation.mapped('payment_amount')),
                'estimated_available': False, 'estimated_isss': 0, 'estimated_afp': 0,
                'estimated_isr': 0, 'estimated_net': 0, 'estimated_isss_rate': 0,
                'estimated_earnings': 0, 'estimated_deductions': 0,
                'estimated_afp_rate': 0, 'estimated_isr_rate': 0,
            }
            trial = self.env['hr.payroll.line'].new(dict(line._get_payroll_line_values(), payroll_id=preview))
            try:
                trial._compute_preliminary_totals()
            except ValidationError as error:
                warnings.append(str(error))
            else:
                parameters = (trial.isss_parameter_id, trial.afp_parameter_id, trial.isr_table_id)
                if self.prepayroll_type == 'regular' and (
                    any(not parameter or not parameter.active or parameter.date_from > self.date_end
                        or (parameter.date_to and parameter.date_to < self.date_end) for parameter in parameters)
                    or not trial.isr_table_id.bracket_ids
                ):
                    warnings.append(_('Faltan tasas o tablas vigentes para esta compañía y período.'))
                else:
                    values.update(
                        estimated_available=True, estimated_isss=trial.isss_employee_amount,
                        estimated_afp=trial.afp_employee_amount, estimated_isr=trial.income_tax_amount,
                        estimated_net=trial.net_before_advance, estimated_isss_rate=trial.isss_rate_snapshot,
                        estimated_earnings=trial.total_earned, estimated_deductions=trial.total_deductions,
                        estimated_afp_rate=trial.afp_rate_snapshot, estimated_isr_rate=trial.isr_rate_snapshot,
                    )
            if not values['estimated_available']:
                incomplete_employees.add(line.employee_id.id)
            employee_totals[line.employee_id.id] += values['estimated_net']
            values['review_warning'] = '\n'.join(warnings) or False
            estimates[line.id] = values

        other_lines = self.line_ids - lines
        for line in other_lines:
            if not line.estimated_available:
                incomplete_employees.add(line.employee_id.id)
            employee_totals[line.employee_id.id] += line.estimated_net

        for line in lines | other_lines.filtered(lambda row: row.employee_id in lines.employee_id):
            employee_id = line.employee_id.id
            values = estimates.get(line.id, {})
            prior_net = previous_totals.get(employee_id)
            comparable = prior_net is not None and employee_id not in incomplete_employees
            values.update(
                previous_payroll_id=previous.id if prior_net is not None else False,
                previous_employee_net=prior_net or 0.0,
                employee_net_difference=self.company_id.currency_id.round(employee_totals[employee_id] - prior_net)
                if comparable else 0.0,
                previous_comparable=comparable,
            )
            changed = {
                field: value for field, value in values.items()
                if (line[field].id if field == 'previous_payroll_id' else line[field]) != value
            }
            if changed:
                line.write(changed)


class HrPrepayrollLineReview(models.Model):
    _inherit = 'hr.prepayroll.line'

    review_warning = fields.Text(string='Advertencias', readonly=True, copy=False)
    worked_days_snapshot = fields.Integer(string='Días con asistencia', readonly=True, copy=False)
    worked_hours_snapshot = fields.Float(string='Horas trabajadas', readonly=True, copy=False, digits=(16, 4))
    vacation_days_snapshot = fields.Float(string='Días de vacaciones pagados', readonly=True, copy=False)
    vacation_paid_snapshot = fields.Monetary(string='Vacaciones pagadas por separado', readonly=True, copy=False)
    estimated_available = fields.Boolean(string='Estimación disponible', readonly=True, copy=False)
    estimated_isss = fields.Monetary(string='ISSS estimado', readonly=True, copy=False)
    estimated_afp = fields.Monetary(string='AFP estimada', readonly=True, copy=False)
    estimated_isr = fields.Monetary(string='ISR estimado', readonly=True, copy=False)
    estimated_earnings = fields.Monetary(string='Ingresos estimados', readonly=True, copy=False)
    estimated_deductions = fields.Monetary(string='Deducciones estimadas', readonly=True, copy=False)
    estimated_net = fields.Monetary(string='Neto estimado antes de anticipos', readonly=True, copy=False)
    estimated_isss_rate = fields.Float(string='Tasa ISSS utilizada (%)', readonly=True, copy=False)
    estimated_afp_rate = fields.Float(string='Tasa AFP utilizada (%)', readonly=True, copy=False)
    estimated_isr_rate = fields.Float(string='Tasa ISR utilizada (%)', readonly=True, copy=False)
    previous_payroll_id = fields.Many2one(
        'hr.payroll', string='Planilla anterior', readonly=True, copy=False, check_company=True, ondelete='set null',
    )
    previous_employee_net = fields.Monetary(string='Neto anterior del empleado', readonly=True, copy=False)
    employee_net_difference = fields.Monetary(string='Diferencia por empleado', readonly=True, copy=False)
    previous_comparable = fields.Boolean(string='Comparación disponible', readonly=True, copy=False)

    def action_recalculate(self):
        self.check_access('write')
        for period, lines in self.grouped('prepayroll_id').items():
            period._recalculate_lines(lines)

    def action_open_manual_incident(self):
        self.ensure_one()
        self.check_access('write')
        require_group(self, USER)
        period = self.prepayroll_id
        if period.state not in ('draft', 'loaded') or period.is_test:
            raise ValidationError(_('Las incidencias reales se registran desde una preplanilla oficial en preparación.'))
        return {
            'type': 'ir.actions.act_window', 'name': _('Registrar incidencia para aprobación'),
            'res_model': 'hr.employee.incident', 'views': [(False, 'form')], 'target': 'new',
            'context': {
                'default_company_id': period.company_id.id, 'default_employee_id': self.employee_id.id,
                'default_contract_id': self.contract_id.id, 'default_date': max(period.date_start, self.contract_id.date_start),
            },
        }
