from datetime import date
from math import isfinite

from dateutil.easter import easter
from odoo import _, api, fields, models
from odoo.exceptions import ValidationError

from ..company_scope import check_allowed_company
from .payroll_parameter_utils import check_effective_periods, find_effective_parameter


# Technical keys are shared by the catalogs and the calculations that consume them.
POLICIES = {
    'bonus_short': ('bonus', 'Aguinaldo, menos de 3 años', 'days'),
    'bonus_middle': ('bonus', 'Aguinaldo, de 3 a menos de 10 años', 'days'),
    'bonus_long': ('bonus', 'Aguinaldo, a partir de 10 años', 'days'),
    'vacation_days': ('vacation', 'Días por año de servicio', 'days'),
    'vacation_worked_days': ('vacation', 'Días trabajados requeridos', 'days'),
    'vacation_premium': ('vacation', 'Prima sobre la remuneración', 'percent'),
    'night_start': ('night', 'Inicio de jornada nocturna', 'hour'),
    'night_max_daily': ('night', 'Límite diario de jornada nocturna', 'hour'),
    'night_end': ('night', 'Fin de jornada nocturna', 'hour'),
    'dismissal_days': ('dismissal', 'Despido sin causa, días por año', 'days'),
    'dismissal_min': ('dismissal', 'Despido sin causa, mínimo', 'days'),
    'dismissal_cap': ('dismissal', 'Despido sin causa, tope en salarios mínimos', 'factor'),
    'resignation_years': ('resignation', 'Antigüedad mínima', 'years'),
    'resignation_days': ('resignation', 'Días por año completo', 'days'),
    'resignation_cap': ('resignation', 'Tope en salarios mínimos', 'factor'),
    'sick_common_wait': ('sick', 'Espera ISSS, enfermedad común', 'days'),
    'sick_occupational_wait': ('sick', 'Espera ISSS, riesgo profesional', 'days'),
    'sick_maternity_wait': ('sick', 'Espera ISSS, maternidad', 'days'),
    'sick_common_rate': ('sick', 'Subsidio ISSS, enfermedad común', 'percent'),
    'sick_occupational_rate': ('sick', 'Subsidio ISSS, riesgo profesional', 'percent'),
    'sick_maternity_rate': ('sick', 'Subsidio ISSS, maternidad', 'percent'),
    'sick_employer_rate': ('sick', 'Prestación patronal, enfermedad común y maternidad', 'percent'),
    'holiday_fixed': ('holiday', 'Asuetos nacionales de fecha fija', 'calendar'),
    'holiday_easter': ('holiday', 'Días previos a Pascua', 'days'),
    'holiday_special': ('holiday', 'Asueto nacional especial por decreto', 'days'),
    'isr_recalc_first': ('isr', 'Primer mes de recálculo', 'month'),
    'isr_recalc_second': ('isr', 'Segundo mes de recálculo', 'month'),
}


class HrSvLegalPolicy(models.Model):
    _name = 'hr.sv.legal.policy'
    _inherit = ['rrhh.velatek.company.scope', 'hr.sv.legal.version']
    _description = 'Regla legal de El Salvador'
    _order = 'category, code, date_from desc'

    name = fields.Char(required=True, tracking=True)
    code = fields.Selection([(key, policy[1]) for key, policy in POLICIES.items()], required=True, tracking=True, index=True)
    category = fields.Selection([
        ('bonus', 'Aguinaldo'), ('vacation', 'Vacaciones'), ('night', 'Jornada nocturna'),
        ('dismissal', 'Indemnización'), ('resignation', 'Renuncia voluntaria'),
        ('sick', 'Incapacidades'), ('holiday', 'Asuetos'), ('isr', 'Recálculos de ISR'),
    ], compute='_compute_classification', store=True, index=True)
    unit = fields.Selection([
        ('days', 'Días'), ('percent', 'Porcentaje'), ('hour', 'Hora del día (0 a 24)'),
        ('factor', 'Multiplicador'), ('years', 'Años'), ('calendar', 'Mes-día'), ('month', 'Mes (1 a 12)'),
    ], compute='_compute_classification', store=True)
    value = fields.Float(string='Valor', tracking=True)
    calendar_dates = fields.Char(string='Fechas (MM-DD separadas por comas)', tracking=True)
    date_from = fields.Date(string='Vigente desde', required=True, index=True, tracking=True)
    date_to = fields.Date(string='Vigente hasta', index=True, tracking=True)
    legal_reference = fields.Char(string='Referencia normativa', required=True, tracking=True)
    company_id = fields.Many2one('res.company', string='Compañía', index=True, tracking=True)
    active = fields.Boolean(default=True)
    notes = fields.Text(string='Condiciones y respaldo', tracking=True)

    @api.depends('code')
    def _compute_classification(self):
        for row in self:
            category, _, unit = POLICIES.get(row.code, (False, False, False))
            row.category = category
            row.unit = unit

    def _legal_scope_fields(self):
        return ('code', 'company_id')

    def _legal_predecessor(self):
        if self.code == 'holiday_special':
            return self.browse()
        return super()._legal_predecessor()

    @api.constrains('code', 'company_id', 'date_from', 'date_to', 'active')
    def _check_overlap(self):
        check_effective_periods(self, self._legal_scope_fields())

    def _check_legal_payload(self):
        super()._check_legal_payload()
        if self.unit == 'calendar':
            try:
                dates = [date.fromisoformat(f'2000-{day.strip()}') for day in self.calendar_dates.split(',')]
                if len(dates) != len(set(dates)):
                    raise ValueError
            except (AttributeError, ValueError):
                raise ValidationError(_('Indique fechas distintas y válidas en formato MM-DD.')) from None
        elif (not isfinite(self.value) or self.value < 0
              or (self.unit in ('days', 'years', 'month') and self.value != int(self.value))
              or (self.unit == 'month' and not 1 <= self.value <= 12)
              or (self.unit == 'percent' and self.value > 100)
              or (self.unit == 'hour' and self.value >= 24)):
            raise ValidationError(_('El valor no corresponde a la unidad configurada.'))
        if self.code == 'holiday_special' and not self.date_to:
            raise ValidationError(_('Indique la fecha final del asueto especial.'))

    @api.model
    def _effective_policy(self, code, day, company=None, optional=False):
        company_id = company.id if company else self.env.company.id
        check_allowed_company(self, company_id)
        domain = [
            ('code', '=', code), ('active', '=', True), ('date_from', '<=', day),
            '|', ('date_to', '=', False), ('date_to', '>=', day),
        ]
        for scope in (company_id, False):
            row = find_effective_parameter(self, domain + [('company_id', '=', scope)])
            if row:
                return row
        if optional:
            return self.browse()
        raise ValidationError(_('Falta una versión vigente de %s para %s.', POLICIES[code][1], day))

    @api.model
    def _policy_value(self, code, day, company=None):
        return self._effective_policy(code, day, company).value

    @api.model
    def _national_holiday(self, day, company):
        fixed = self._effective_policy('holiday_fixed', day, company)
        dates = {day_text.strip() for day_text in fixed.calendar_dates.split(',')}
        paschal_days = self._policy_value('holiday_easter', day, company)
        return (day.strftime('%m-%d') in dates or 0 < (easter(day.year) - day).days <= paschal_days
                or bool(self._effective_policy('holiday_special', day, company, optional=True)))

    @api.model
    def _isr_recalculation_month(self, day, company):
        return bool(self._isr_recalculation_frequency(day, company))

    @api.model
    def _isr_recalculation_frequency(self, day, company):
        for slot in ('recalc_first', 'recalc_second'):
            policy = self._effective_policy(f'isr_{slot}', day, company, optional=True)
            if policy and day.month == policy.value:
                return slot
        return False
