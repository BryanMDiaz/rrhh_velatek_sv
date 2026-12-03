from odoo import models, fields

from ...compatibility import EMPLOYEE_CONTRACTS

class HrEmployeeLoanTemplate(models.Model):
    _name = 'hr.employee.loan.template'
    _inherit = ['rrhh.velatek.company.scope']
    _check_company_auto = True

    _velatek_company_dependencies = (
        ('hr.employee.loan', 'loan_template_id'),
    )
    _description = 'Plantilla de Préstamo'
    _order = 'name'

    name = fields.Char(string='Nombre de la Plantilla', required=True)
    active = fields.Boolean(string='Activo', default=True)
    loan_type_id = fields.Many2one('hr.employee.loan.type', string='Tipo de Préstamo', check_company=True)
    is_default = fields.Boolean(string='Por defecto para el tipo de préstamo')
    version = fields.Integer(string='Versión', default=1)
    company_id = fields.Many2one('res.company', string='Compañía', default=lambda self: self.env.company, index=True)
    notes = fields.Text(string='Descripción y Notas')
    body_html = fields.Html(
        string='Contenido', 
        sanitize=False, 
        help="Puede usar variables como: {{empresa_nombre}}, {{empleado_nombre}}, {{empleado_documento}}, {{prestamo_referencia}}, {{prestamo_monto}}, {{prestamo_intereses}}, {{prestamo_total}}, {{numero_cuotas}}, {{cuota_inicial}}, {{frecuencia_descuento}}, {{fecha_primer_descuento}}, {{tabla_amortizacion}}, {{representante_empresa}}, etc."
    )

    def action_preview_template(self):
        self.ensure_one()
        # Buscar el préstamo más reciente o el primero disponible para precargarlo
        loan = self.env['hr.employee.loan'].search([
            ('company_id', '=', self.company_id.id)
        ], order='id desc', limit=1)
        
        emp = loan.employee_id if loan else self.env['hr.employee'].search([
            ('company_id', '=', self.company_id.id),
            (f'{EMPLOYEE_CONTRACTS}.state', '=', 'open')
        ], limit=1)
        
        contract = loan.contract_id
        if not loan and emp:
            contract = emp[EMPLOYEE_CONTRACTS].filtered(lambda row: row.state == 'open')[:1]

        wizard = self.env['hr.loan.template.preview.wizard'].create({
            'template_id': self.id,
            'employee_id': emp.id if emp else False,
            'contract_id': contract.id if contract else False,
            'loan_id': loan.id if loan else False,
        })
        wizard._render_preview()

        return {
            'name': f'Vista Previa: {self.name}',
            'type': 'ir.actions.act_window',
            'res_model': 'hr.loan.template.preview.wizard',
            'view_mode': 'form',
            'res_id': wizard.id,
            'target': 'new',
        }
