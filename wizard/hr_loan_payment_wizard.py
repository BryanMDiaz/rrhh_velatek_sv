from math import isfinite

from odoo import models, fields, api, _
from odoo.exceptions import ValidationError

from ..models.operational_security import MANAGER, require_group


class HrLoanPaymentWizard(models.TransientModel):
    _name = 'hr.loan.payment.wizard'
    _check_company_auto = True
    _description = 'Wizard de Abono a Préstamo'

    loan_id = fields.Many2one('hr.employee.loan', string='Préstamo', required=True, check_company=True)
    company_id = fields.Many2one(related='loan_id.company_id')
    move_id = fields.Many2one('account.move', string='Asiento de abono', check_company=True, groups='account.group_account_user')
    date = fields.Date(string='Fecha', required=True, default=fields.Date.context_today)
    amount = fields.Monetary(string='Monto', required=True)
    currency_id = fields.Many2one('res.currency', related='loan_id.currency_id')
    payment_method = fields.Char(string='Método de Pago')
    reference = fields.Char(string='Referencia', required=True)
    notes = fields.Text(string='Notas')
    
    is_partial_warning = fields.Boolean(default=False)
    suggested_amount = fields.Monetary(string='Cuota Sugerida', compute='_compute_suggested_amount')

    @api.depends('loan_id')
    def _compute_suggested_amount(self):
        for rec in self:
            pending = rec.loan_id.installment_ids.filtered(lambda i: i.state in ('pending', 'scheduled')).sorted('scheduled_date')
            rec.suggested_amount = pending[0].remaining_amount if pending else 0.0

    def action_register_payment(self):
        self.ensure_one()
        loan = self.loan_id
        require_group(loan, MANAGER)
        loan._velatek_lock_loan_operations()
        if loan.state != 'active' or (loan.is_salary_advance and not loan.departure_balance_pending):
            raise ValidationError(_('Registre abonos de préstamos activos o de anticipos pendientes tras el retiro.'))
        currency = loan.currency_id
        reference = ' '.join((self.reference or '').split())
        if not reference or not isfinite(self.amount) or self.date > fields.Date.context_today(self) or (
            loan.disbursement_date and self.date < loan.disbursement_date
        ):
            raise ValidationError(_('Ingrese una referencia, un monto válido y la fecha real del abono.'))
        key = f'cash:{reference.casefold()}'
        if loan.operation_ids.filtered(lambda operation: operation.operation_key == key):
            raise ValidationError(_('Ya se registró un abono con esta referencia.'))
        amount = currency.round(self.amount)
        if currency.compare_amounts(amount, 0) <= 0:
            raise ValidationError(_('El monto del abono debe ser mayor a cero.'))
        if currency.compare_amounts(amount, loan.remaining_balance) > 0:
            raise ValidationError(_('No puede abonar más del saldo pendiente.'))

        line_model = self.env['hr.payroll.line'].sudo()
        reservation_domain = [
            ('payroll_id.state', '=', 'validated'), ('payroll_id.is_test', '=', False),
            ('payroll_id.company_id', '=', loan.company_id.id),
        ]
        if loan.is_salary_advance:
            reservation_domain += [
                ('employee_id', '=', loan.employee_id.id), ('contract_id', '=', loan.contract_id.id),
                ('payroll_id.date_start', '=', loan.advance_date_start), ('payroll_id.date_end', '=', loan.advance_date_end),
                ('salary_advance_amount', '>', 0),
            ]
        else:
            reservation_domain.append(('loan_installment_ids', 'in', loan.installment_ids.ids))
        reserved = line_model.search(reservation_domain, limit=1)
        if reserved:
            raise ValidationError(_('La planilla %s ya está validada con cuotas de este préstamo. Vuelva a borrador antes de registrar el abono y recalcule el descuento.') % reserved.payroll_id.name)

        amount_to_distribute = amount
        pending_installments = self.loan_id.installment_ids.filtered(lambda i: i.state in ('pending', 'scheduled')).sorted('scheduled_date')
        
        if pending_installments and currency.compare_amounts(amount, pending_installments[0].remaining_amount) < 0 and not self.is_partial_warning:
            self.is_partial_warning = True
            return {
                'type': 'ir.actions.act_window',
                'res_model': 'hr.loan.payment.wizard',
                'view_mode': 'form',
                'res_id': self.id,
                'target': 'new',
            }
        
        move = self.sudo().move_id.with_env(self.env)
        interest = loan._velatek_interest_for_payment(amount)
        loan._velatek_check_accounting_evidence(move, amount, -1, self.date, interest=interest)
        loan._velatek_record_loan_operation('cash', amount, self.date, reference, key,
                                            move_id=move.id, interest_amount=interest,
                                            payment_method=self.payment_method, notes=self.notes)
        for installment in pending_installments:
            if currency.is_zero(amount_to_distribute):
                break
            applied = min(installment.remaining_amount, amount_to_distribute)
            installment._velatek_apply_installment_payment(applied, self.date, reference=reference)
            amount_to_distribute = currency.round(amount_to_distribute - applied)
        if not currency.is_zero(amount_to_distribute):
            raise ValidationError(_('El calendario no permite aplicar el abono completo. Revise las cuotas pendientes.'))
        return {'type': 'ir.actions.act_window_close'}
