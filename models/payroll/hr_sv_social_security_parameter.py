from odoo import models, fields, api, _
from odoo.exceptions import ValidationError
from ..company_scope import check_allowed_company
from .payroll_parameter_utils import check_effective_periods, find_effective_parameter

class HrSvSocialSecurityParameter(models.Model):
    _name = 'hr.sv.social.security.parameter'
    _inherit = ['rrhh.velatek.company.scope', 'hr.sv.legal.version']
    _check_company_auto = True
    _description = 'Parámetro de Seguridad Social (ISSS)'
    _order = 'date_from desc, id desc'

    name = fields.Char(string='Nombre', required=True, tracking=True)
    code = fields.Char(string='Código', default='isss_general', required=True, tracking=True)
    date_from = fields.Date(string='Vigencia Desde', required=True, index=True, tracking=True)
    date_to = fields.Date(string='Vigencia Hasta', index=True, tracking=True)
    
    employee_rate = fields.Float(string='Tasa Empleado (%)', required=True, default=3.0, help="Porcentaje aportado por el empleado, ej. 3.0 para 3%", tracking=True)
    employer_rate = fields.Float(string='Tasa Patrono (%)', required=True, default=7.5, help="Porcentaje aportado por el patrono, ej. 7.5 para 7.5%", tracking=True)
    
    min_base = fields.Float(string='Base Mínima Mensual', default=0.0, tracking=True)
    max_base = fields.Float(string='Base Máxima Mensual', default=1000.0, tracking=True)
    
    company_id = fields.Many2one('res.company', string='Compañía', default=lambda self: self.env.company, required=False, index=True)
    active = fields.Boolean(string='Activo', default=True)
    legal_reference = fields.Char(string='Referencia Legal', tracking=True)
    notes = fields.Text(string='Notas')

    def _legal_scope_fields(self):
        return ('code', 'company_id')

    def _check_legal_payload(self):
        super()._check_legal_payload()
        if not (0 <= self.employee_rate <= 100 and 0 <= self.employer_rate <= 100
                and self.min_base >= 0 and (not self.max_base or self.max_base >= self.min_base)):
            raise ValidationError(_('Revise los porcentajes y las bases de cotización.'))

    @api.constrains('date_from', 'date_to', 'code', 'company_id', 'active')
    def _check_overlap(self):
        check_effective_periods(self, ('code', 'company_id'))

    @api.model
    def get_active_parameter(self, date, company=None, code='isss_general'):
        date_val = fields.Date.to_date(date) if date else fields.Date.today()
        company_id = company.id if hasattr(company, 'id') and company else (company if isinstance(company, int) and company else self.env.company.id)
        check_allowed_company(self, company_id)
        
        base_domain = [
            ('code', '=', code),
            ('active', '=', True),
            ('date_from', '<=', date_val),
            '|', ('date_to', '=', False), ('date_to', '>=', date_val),
        ]
        
        # 1. Company specific
        if company_id:
            param = find_effective_parameter(self, base_domain + [('company_id', '=', company_id)])
            if param:
                return param
        
        # 2. Global (company_id = False)
        param = find_effective_parameter(self, base_domain + [('company_id', '=', False)])
        if param:
            return param

        raise ValidationError(_("No hay parámetros vigentes de ISSS para la compañía y fecha %s. Configure la vigencia antes de calcular la planilla.") % date_val)

    def calculate_isss(self, earnings, payment_frequency, currency=None):
        self.ensure_one()
        if earnings <= 0:
            return 0.0, 0.0, 0.0

        freq_factors = {
            'monthly': 1.0,
            'biweekly': 0.5,
            'weekly': 250.0 / 1000.0,
            'fourteen_days': 466.67 / 1000.0,
        }
        factor = freq_factors.get(payment_frequency, 1.0)
        
        adjusted_max_base = self.max_base * factor if self.max_base > 0 else earnings
        adjusted_min_base = self.min_base * factor if self.min_base > 0 else 0.0
        
        subject_base = min(earnings, adjusted_max_base)
        if subject_base < adjusted_min_base:
            subject_base = adjusted_min_base

        emp_amount = (currency or self.company_id.currency_id or self.env.company.currency_id).round(subject_base * (self.employee_rate / 100.0))
        empr_amount = (currency or self.company_id.currency_id or self.env.company.currency_id).round(subject_base * (self.employer_rate / 100.0))
        return emp_amount, empr_amount, subject_base
