from math import isfinite

from odoo import models, fields, api
from odoo.tools.float_utils import float_compare
from odoo.exceptions import ValidationError

class HrEmployeeBeneficiary(models.Model):
    _name = 'hr.employee.beneficiary'
    _inherit = ['rrhh.velatek.company.scope']
    _check_company_auto = True
    _description = 'Employee Beneficiary'

    name = fields.Char(string='Nombre', required=True)
    relationship = fields.Char(string='Parentesco', required=True)
    birthdate = fields.Date(string='Fecha de nacimiento')
    percentage = fields.Float(string='Porcentaje', default=0.0)
    is_economic_dependent = fields.Boolean(
        string='Dependiente económico',
        help='Incluye el nombre completo en las plantillas de contrato que solicitan dependientes económicos.',
    )
    employee_id = fields.Many2one('hr.employee', string='Empleado', required=True, ondelete='cascade', check_company=True, index=True)
    company_id = fields.Many2one(related='employee_id.company_id', store=True, index=True)

    @api.constrains('percentage', 'employee_id')
    def _check_percentage_sum(self):
        for record in self:
            if not isfinite(record.percentage) or not 0.0 <= record.percentage <= 100.0:
                raise ValidationError('El porcentaje individual debe estar entre 0 % y 100 %.')
            if record.employee_id:
                total_percentage = sum(record.employee_id.velatek_beneficiary_ids.mapped('percentage'))
                if float_compare(total_percentage, 100.0, precision_digits=10) > 0:
                    raise ValidationError('La suma de los porcentajes de todos los beneficiarios no puede superar el 100%.')
