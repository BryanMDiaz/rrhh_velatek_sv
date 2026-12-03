from odoo import models, fields, api, _
from odoo.exceptions import ValidationError

class HrEmployeeLoanInstallment(models.Model):
    _name = 'hr.employee.loan.installment'
    _inherit = ['rrhh.velatek.company.scope']
    _check_company_auto = True
    _description = 'Cuota de Préstamo'
    _order = 'scheduled_date, sequence'

    loan_id = fields.Many2one('hr.employee.loan', string='Préstamo', required=True, ondelete='cascade', check_company=True, index=True)
    company_id = fields.Many2one(related='loan_id.company_id', store=True, index=True)
    sequence = fields.Integer(string='No.', required=True)

    scheduled_date = fields.Date(string='Fecha Programada', required=True, index=True)
    
    payroll_period_start = fields.Date(string='Inicio de Período')
    payroll_period_end = fields.Date(string='Fin de Período')

    amount = fields.Monetary(string='Monto de Cuota', required=True)
    paid_amount = fields.Monetary(string='Monto Pagado', default=0.0)
    remaining_amount = fields.Monetary(string='Saldo de Cuota', compute='_compute_remaining_amount', store=True)

    state = fields.Selection([
        ('pending', 'Pendiente'),
        ('scheduled', 'En Preplanilla'),
        ('deducted', 'Deducido'),
        ('paid', 'Pagado'),
        ('skipped', 'Omitido'),
        ('cancelled', 'Cancelado')
    ], string='Estado', default='pending', required=True)

    payroll_id = fields.Many2one('hr.payroll', string='Planilla Relacionada', ondelete='set null', check_company=True, index=True)
    payroll_line_id = fields.Many2one('hr.payroll.line', string='Línea de Planilla', ondelete='set null', check_company=True)
    
    payment_origin = fields.Char(string='Planilla', compute='_compute_payment_origin')
    
    @api.depends('payroll_id', 'state', 'paid_amount', 'notes')
    def _compute_payment_origin(self):
        for rec in self:
            if rec.payroll_id:
                rec.payment_origin = rec.payroll_id.name
            elif rec.paid_amount > 0 and not rec.payroll_id:
                rec.payment_origin = "Abono Directo"
            else:
                rec.payment_origin = ""
    
    payment_date = fields.Date(string='Fecha de Pago', index=True)
    notes = fields.Text(string='Notas')

    currency_id = fields.Many2one('res.currency', related='loan_id.currency_id')

    _sql_constraints = [
        ('loan_sequence_unique', 'unique(loan_id, sequence)', 'El número de cuota ya existe para este préstamo.'),
    ]

    @api.constrains('loan_id', 'payroll_id', 'payroll_line_id')
    def _check_payroll_line(self):
        for installment in self.filtered('payroll_line_id'):
            line = installment.payroll_line_id
            if line.employee_id != installment.loan_id.employee_id or line.payroll_id != installment.payroll_id:
                raise ValidationError(_('La cuota debe vincularse a la línea del empleado en la planilla indicada.'))

    @api.depends('amount', 'paid_amount')
    def _compute_remaining_amount(self):
        for inst in self:
            inst.remaining_amount = inst.amount - inst.paid_amount
