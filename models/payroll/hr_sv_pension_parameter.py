from odoo import models, fields, api, _
from odoo.exceptions import ValidationError
from ..company_scope import check_allowed_company
from .payroll_parameter_utils import check_effective_periods, find_effective_parameter

class HrSvPensionParameter(models.Model):
    _name = 'hr.sv.pension.parameter'
    _inherit = ['rrhh.velatek.company.scope', 'hr.sv.legal.version']
    _check_company_auto = True
    _description = 'Parámetro de Fondo de Pensiones (AFP)'
    _order = 'date_from desc, id desc'

    name = fields.Char(string='Nombre', required=True, tracking=True)
    code = fields.Char(string='Código', default='afp_general', required=True, tracking=True)
    date_from = fields.Date(string='Vigencia Desde', required=True, index=True, tracking=True)
    date_to = fields.Date(string='Vigencia Hasta', index=True, tracking=True)
    
    employee_rate = fields.Float(string='Tasa Empleado (%)', required=True, default=7.25, help="Porcentaje aportado por el empleado, ej. 7.25 para 7.25%", tracking=True)
    employer_rate = fields.Float(string='Tasa Patrono (%)', required=True, default=8.75, help="Porcentaje aportado por el patrono, ej. 8.75 para 8.75%", tracking=True)
    
    min_base = fields.Float(string='Base Mínima Mensual', default=0.0, tracking=True)
    max_base = fields.Float(string='Base Máxima Mensual', default=0.0, help='Cero significa sin techo. Para una vigencia nueva, autorice el uso del tope con respaldo normativo.', tracking=True)
    
    apply_max_base = fields.Boolean(string='Aplicar el tope de esta vigencia', tracking=True)

    afp_id = fields.Many2one('hr.afp', string='Administradora (AFP)', tracking=True)
    company_id = fields.Many2one('res.company', string='Compañía', default=lambda self: self.env.company, required=False, index=True)
    active = fields.Boolean(string='Activo', default=True)
    legal_reference = fields.Char(string='Referencia Legal', tracking=True)
    notes = fields.Text(string='Notas')

    def _legal_scope_fields(self):
        return ('code', 'company_id', 'afp_id')

    def _check_legal_payload(self):
        super()._check_legal_payload()
        if not (0 <= self.employee_rate <= 100 and 0 <= self.employer_rate <= 100
                and self.min_base >= 0 and (not self.max_base or self.max_base >= self.min_base)):
            raise ValidationError(_('Revise los porcentajes y las bases de cotización.'))

    @api.constrains('date_from', 'date_to', 'code', 'company_id', 'afp_id', 'active')
    def _check_overlap(self):
        check_effective_periods(self, ('code', 'company_id', 'afp_id'))

    @api.model
    def get_active_parameter(self, date, company=None, code='afp_general', afp_id=None):
        date_val = fields.Date.to_date(date) if date else fields.Date.today()
        company_id = company.id if hasattr(company, 'id') and company else (company if isinstance(company, int) and company else self.env.company.id)
        check_allowed_company(self, company_id)
        afp_val = afp_id.id if hasattr(afp_id, 'id') and afp_id else (afp_id if isinstance(afp_id, int) else None)
        
        base_domain = [
            ('code', '=', code),
            ('active', '=', True),
            ('date_from', '<=', date_val),
            '|', ('date_to', '=', False), ('date_to', '>=', date_val),
        ]

        if afp_val:
            if company_id:
                param = find_effective_parameter(self, base_domain + [('company_id', '=', company_id), ('afp_id', '=', afp_val)])
                if param:
                    return param
            param = find_effective_parameter(self, base_domain + [('company_id', '=', False), ('afp_id', '=', afp_val)])
            if param:
                return param

        if company_id:
            param = find_effective_parameter(self, base_domain + [('company_id', '=', company_id), ('afp_id', '=', False)])
            if param:
                return param

        param = find_effective_parameter(self, base_domain + [('company_id', '=', False), ('afp_id', '=', False)])
        if param:
            return param

        raise ValidationError(_("No hay parámetros vigentes de AFP para la compañía y fecha %s. Configure la vigencia antes de calcular la planilla.") % date_val)

    def calculate_afp(self, earnings, payment_frequency, ref_date=None, currency=None):
        self.ensure_one()
        if earnings <= 0:
            return 0.0, 0.0, 0.0

        freq_factors = {
            'monthly': 1.0,
            'biweekly': 0.5,
            'weekly': 0.25,
            'fourteen_days': 14.0 / 30.0,
        }
        factor = freq_factors.get(payment_frequency, 1.0)
        
        ref_date = fields.Date.to_date(ref_date) if ref_date else fields.Date.context_today(self)
        cap = self.max_base if self.apply_max_base or ref_date < fields.Date.to_date('2023-01-01') else 0.0
        adjusted_max_base = cap * factor if cap > 0 else earnings
        adjusted_min_base = self.min_base * factor if self.min_base > 0 else 0.0
        
        subject_base = min(earnings, adjusted_max_base)
        if subject_base < adjusted_min_base:
            subject_base = adjusted_min_base

        emp_amount = (currency or self.company_id.currency_id or self.env.company.currency_id).round(subject_base * (self.employee_rate / 100.0))
        empr_amount = (currency or self.company_id.currency_id or self.env.company.currency_id).round(subject_base * (self.employer_rate / 100.0))
        return emp_amount, empr_amount, subject_base
