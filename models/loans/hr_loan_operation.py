from math import isfinite

from odoo import _, api, fields, models
from odoo.exceptions import AccessError, ValidationError

from ..operational_security import MANAGER, USER, require_group


LOAN_TOKEN = object()


class HrLoanOperation(models.Model):
    _name = 'hr.employee.loan.operation'
    _description = 'Movimiento efectivo de préstamo o anticipo'
    _inherit = ['rrhh.velatek.company.scope']
    _check_company_auto = True
    _order = 'date desc, id desc'

    loan_id = fields.Many2one('hr.employee.loan', required=True, index=True, check_company=True, ondelete='restrict')
    company_id = fields.Many2one(related='loan_id.company_id', store=True, index=True)
    currency_id = fields.Many2one(related='loan_id.currency_id')
    installment_id = fields.Many2one('hr.employee.loan.installment', check_company=True, ondelete='restrict', index=True)
    payroll_id = fields.Many2one('hr.payroll', check_company=True, ondelete='restrict', index=True)
    payroll_line_id = fields.Many2one('hr.payroll.line', check_company=True, ondelete='restrict')
    move_id = fields.Many2one('account.move', check_company=True, ondelete='restrict', groups='account.group_account_readonly', index=True)
    date = fields.Date(required=True, index=True)
    kind = fields.Selection([
        ('disbursement', 'Desembolso'), ('cash', 'Abono extraordinario'), ('payroll', 'Descuento en planilla'),
    ], string='Movimiento', required=True)
    amount = fields.Monetary(required=True)
    interest_amount = fields.Monetary(string='Interés aplicado', readonly=True)
    reference = fields.Char(required=True)
    payment_method = fields.Char(string="Método de pago")
    notes = fields.Text(string="Notas")
    operation_key = fields.Char(required=True, copy=False)
    recorded_by_id = fields.Many2one('res.users', string='Registrado por', required=True, ondelete='restrict')

    _sql_constraints = [
        ('loan_operation_uniq', 'unique(loan_id, operation_key)', 'El movimiento ya está registrado.'),
        ('operation_positive', 'check(amount > 0)', 'El importe del movimiento debe ser positivo.'),
        ('accounting_source_exclusive', '', 'El asiento ya respalda una operación de préstamo o anticipo.'),
    ]

    def init(self):
        super().init()
        self.env.cr.execute("""
            CREATE UNIQUE INDEX IF NOT EXISTS hr_employee_loan_operation_accounting_source_exclusive
                ON hr_employee_loan_operation (move_id)
             WHERE move_id IS NOT NULL AND kind IN ('cash', 'disbursement') AND installment_id IS NULL
        """)


class HrEmployeeLoanWorkflow(models.Model):
    _inherit = 'hr.employee.loan'

    managed_loan = fields.Boolean(readonly=True, copy=False)
    requested_principal = fields.Monetary(string='Monto solicitado', readonly=True, copy=False)
    approved_principal = fields.Monetary(string='Monto aprobado', readonly=True, copy=False)
    evaluated_by_id = fields.Many2one('res.users', string='Evaluado por', readonly=True, copy=False)
    approval_reference = fields.Char(string='Referencia de autorización de descuento', copy=False)
    disbursement_reference = fields.Char(string='Referencia de desembolso', copy=False)
    disbursement_move_id = fields.Many2one(
        'account.move', string='Asiento de desembolso', check_company=True, copy=False,
        ondelete='restrict', groups='account.group_account_user',
    )
    operation_ids = fields.One2many('hr.employee.loan.operation', 'loan_id', readonly=True)
    departure_balance_pending = fields.Boolean(string='Saldo pendiente tras retiro', compute='_compute_departure_balance', store=True, index=True)

    @api.depends('employee_id.active', 'contract_id.state', 'state', 'remaining_balance')
    def _compute_departure_balance(self):
        for loan in self:
            employment_ended = not loan.employee_id.active or loan.contract_id.state in ('close', 'cancel')
            loan.departure_balance_pending = employment_ended and loan.state == 'active' and loan.remaining_balance > 0

    @api.model_create_multi
    def create(self, vals_list):
        if not self.env.su and any(vals.get('state', 'draft') != 'draft' for vals in vals_list):
            raise AccessError(_('Cree el préstamo en borrador y siga las acciones del expediente.'))
        return super().create([
            dict(vals, state=vals.get('state', 'draft'), managed_loan=vals.get('state', 'draft') == 'draft',
                 requested_principal=0, approved_principal=0, evaluated_by_id=False)
            for vals in vals_list
        ])

    def _velatek_loan_write(self, vals):
        return self.with_context(velatek_loan_operation=LOAN_TOKEN).write(vals)

    def write(self, vals):
        trusted = self.env.context.get('velatek_loan_operation') is LOAN_TOKEN
        if not trusted:
            control = {'managed_loan', 'requested_principal', 'approved_principal', 'evaluated_by_id',
                       'approval_date', 'approved_by_id', 'advance_settled_payroll_id', 'operation_ids'}
            if control & vals.keys() or ('state' in vals and self.filtered(lambda loan: loan.state != vals['state'])):
                raise AccessError(_('Use las acciones del préstamo para cambiar sus autorizaciones o estado.'))
            immutable = {'principal_amount', 'interest_amount', 'company_id', 'employee_id', 'contract_id',
                         'loan_type_id', 'installment_ids', 'payment_frequency', 'installment_interval',
                         'estimated_installments', 'first_payment_date', 'approval_reference', 'signed_contract_document',
                         'signed_contract_filename', 'request_date', 'monthly_payroll_position',
                         'disbursement_move_id', 'disbursement_reference', 'disbursement_date'}
            if immutable & vals.keys() and self.filtered(lambda loan: loan.state in ('active', 'paid', 'cancelled')):
                raise ValidationError(_('Conserve los términos aprobados y el respaldo del desembolso.'))
            if immutable & (vals.keys() - {'disbursement_move_id', 'disbursement_reference', 'disbursement_date'}) and self.filtered(
                lambda loan: loan.state == 'approved'
            ):
                raise ValidationError(_('Los términos aprobados se conservan hasta registrar el desembolso.'))
            if immutable & vals.keys() and self.filtered(lambda loan: loan.state == 'submitted' and loan.evaluated_by_id):
                vals = dict(vals, evaluated_by_id=False)
        return super().write(vals)

    @api.ondelete(at_uninstall=False)
    def _unlink_except_loan_history(self):
        if self.filtered(lambda loan: loan.state in ('approved', 'active', 'paid') or loan.operation_ids):
            raise ValidationError(_('Conserve el historial de préstamos aprobados y desembolsados.'))

    def _velatek_lock_loan_operations(self):
        self.ensure_one()
        self.check_access('write')
        self._lock_advance_employee()
        self.env.cr.execute('UPDATE hr_employee_loan SET write_date = write_date WHERE id = %s', (self.id,))
        self.invalidate_recordset()
        self.installment_ids.invalidate_recordset()

    def _velatek_check_terms(self):
        for loan in self:
            if not all(isfinite(value) for value in (loan.principal_amount, loan.interest_amount)):
                raise ValidationError(_('Los importes del préstamo deben ser finitos.'))
            if loan.principal_amount <= 0 or loan.interest_amount < 0:
                raise ValidationError(_('El principal debe ser positivo y el interés no puede ser negativo.'))
            if loan.interest_amount and (loan.is_salary_advance or loan.loan_type_id.default_interest_type == 'none'):
                raise ValidationError(_('Este tipo de préstamo o anticipo no admite intereses.'))
            if loan.loan_type_id.max_installments and loan.estimated_installments > loan.loan_type_id.max_installments:
                raise ValidationError(_('El calendario supera el máximo de cuotas autorizado para el tipo de préstamo.'))
            expected = loan._get_calendar_amounts()
            scheduled = loan.installment_ids.sorted('sequence')
            if not loan.first_payment_date or len(expected) != len(scheduled):
                raise ValidationError(_('Genere un calendario que coincida con el monto y las cuotas aprobadas.'))
            due = loan.first_payment_date
            for index, (amount, installment) in enumerate(zip(expected, scheduled), 1):
                if (installment.sequence != index or installment.scheduled_date != due
                        or installment.paid_amount or installment.state != 'pending'
                        or loan.currency_id.compare_amounts(amount, installment.amount)):
                    raise ValidationError(_('Genere un calendario que coincida con el monto y las cuotas aprobadas.'))
                if index < len(expected):
                    due = loan._next_installment_date(due)

    def action_submit(self):
        require_group(self, USER)
        for loan in self:
            if loan.state != 'draft':
                raise ValidationError(_('Solo puede enviar solicitudes en borrador.'))
            loan._velatek_check_terms()
        loans = self.with_context(velatek_loan_operation=LOAN_TOKEN)
        result = super(HrEmployeeLoanWorkflow, loans).action_submit()
        for loan in self.filtered(lambda row: row.state == 'submitted' and not row.requested_principal):
            loan._velatek_loan_write({'requested_principal': loan.principal_amount})
        return result

    def _velatek_check_capacity(self):
        self.ensure_one()
        self._compute_capacity()
        highest_installment = max(self.installment_ids.mapped('amount'), default=0)
        if self.capacity_status != 'ok' or self.currency_id.compare_amounts(
            highest_installment, self.available_payment_capacity
        ) > 0:
            raise ValidationError(_('Las cuotas superan la capacidad de pago configurada.'))

    def action_evaluate_loan(self):
        require_group(self, MANAGER)
        self.ensure_one()
        self._velatek_lock_loan_operations()
        if self.state != 'submitted' or self.is_salary_advance:
            raise ValidationError(_('Evalúe una solicitud de préstamo enviada.'))
        self._velatek_check_terms()
        if not (self.approval_reference or '').strip():
            raise ValidationError(_('Registre el respaldo de la autorización de descuento.'))
        self._velatek_check_capacity()
        self._velatek_loan_write({'evaluated_by_id': self.env.uid})

    def action_approve(self):
        require_group(self, MANAGER)
        self.ensure_one()
        self._velatek_lock_loan_operations()
        if self.state != 'submitted' or (self.managed_loan and not self.is_salary_advance and not self.evaluated_by_id):
            raise ValidationError(_('Complete la evaluación antes de aprobar el préstamo.'))
        self._velatek_check_terms()
        if self.managed_loan and not self.is_salary_advance:
            if self.company_id.country_id.code == 'SV' and not (self.loan_type_id.payroll_legal_reference or '').strip():
                raise ValidationError(_('Documente el fundamento aplicable al descuento salarial en el tipo de préstamo.'))
            self._velatek_check_capacity()
        loan = self.with_context(velatek_loan_operation=LOAN_TOKEN)
        result = super(HrEmployeeLoanWorkflow, loan).action_approve()
        loan.write({'approved_principal': loan.principal_amount})
        return result

    def _velatek_interest_for_payment(self, amount):
        self.ensure_one()
        if not self.interest_amount or not self.total_financed:
            return 0.0
        currency = self.currency_id
        rate = self.interest_amount / self.total_financed
        before = currency.round(self.total_paid * rate)
        after = currency.round(min(self.total_paid + amount, self.total_financed) * rate)
        return currency.round(after - before)

    def _velatek_check_accounting_evidence(self, move, amount, direction, date, interest=0.0):
        self.ensure_one()
        company = self.company_id
        if not company.sudo().payroll_journal_id and not move:
            return
        if not self.env.su and not self.env.user.has_group('account.group_account_user'):
            raise AccessError(_('La operación con asiento requiere permisos de Contabilidad.'))
        move.check_access('read')
        account = company.payroll_advance_account_id if self.is_salary_advance else company.payroll_loan_account_id
        if not account or not move or move.state != 'posted' or move.company_id != company or move.date != date or move.reversal_move_ids:
            raise ValidationError(_('Indique un asiento vigente, contabilizado en la misma compañía y fecha, y configure la cuenta del préstamo.'))
        balance = sum(move.line_ids.filtered(lambda row: row.account_id == account).mapped('balance'))
        if self.currency_id.compare_amounts(balance, (amount - interest) * direction):
            raise ValidationError(_('El asiento no coincide con el principal en la cuenta de préstamos o anticipos.'))
        if interest:
            income = company.payroll_loan_interest_account_id
            balance = sum(move.line_ids.filtered(lambda row: row.account_id == income).mapped('balance'))
            if not income or self.currency_id.compare_amounts(balance, -interest):
                raise ValidationError(_('El asiento debe separar el ingreso por intereses del principal.'))

    def _velatek_record_loan_operation(self, kind, amount, date, reference, key, **extra):
        self.ensure_one()
        return self.env['hr.employee.loan.operation'].sudo().create(dict(
            extra, loan_id=self.id, kind=kind, amount=amount, date=date, reference=reference,
            operation_key=key, recorded_by_id=self.env.uid,
        ))

    def action_activate(self):
        require_group(self, MANAGER)
        self.ensure_one()
        self._velatek_lock_loan_operations()
        if self.state != 'approved':
            raise ValidationError(_('Apruebe la solicitud antes de registrar el desembolso.'))
        self._velatek_check_terms()
        date = self.disbursement_date or fields.Date.context_today(self)
        if date > fields.Date.context_today(self) or date < self.request_date or date > self.first_payment_date:
            raise ValidationError(_('La fecha de desembolso debe estar entre la solicitud y el primer descuento y no ser futura.'))
        reference = (self.advance_payment_reference if self.is_salary_advance else self.disbursement_reference) or ''
        if self.managed_loan and not reference.strip():
            raise ValidationError(_('Registre la referencia del desembolso efectivo.'))
        move = self.sudo().disbursement_move_id.with_env(self.env)
        self._velatek_check_accounting_evidence(move, self.principal_amount, 1, date)
        loan = self.with_context(velatek_loan_operation=LOAN_TOKEN)
        result = super(HrEmployeeLoanWorkflow, loan).action_activate()
        loan._velatek_record_loan_operation('disbursement', loan.principal_amount, date, reference or loan.name,
                                            'disbursement', move_id=move.id)
        return result

    def action_cancel(self):
        require_group(self, MANAGER)
        self.ensure_one()
        self._velatek_lock_loan_operations()
        if self.is_salary_advance and self.state in ('active', 'paid'):
            raise ValidationError(_('El anticipo ya fue entregado. Registre la devolución o un ajuste autorizado.'))
        if self.state not in ('draft', 'submitted', 'approved'):
            raise ValidationError(_('Un préstamo entregado requiere registrar la devolución o un ajuste autorizado.'))
        return super(HrEmployeeLoanWorkflow, self.with_context(velatek_loan_operation=LOAN_TOKEN)).action_cancel()


class HrLoanInstallmentOperation(models.Model):
    _inherit = 'hr.employee.loan.installment'

    def write(self, vals):
        if self.env.context.get('velatek_loan_operation') is not LOAN_TOKEN:
            payment_fields = {'paid_amount', 'payment_date', 'payroll_id', 'payroll_line_id'}
            if payment_fields & vals.keys() or vals.get('state') in ('paid', 'deducted'):
                raise AccessError(_('Registre el abono mediante una operación autorizada.'))
            calendar_changed = {'loan_id', 'scheduled_date', 'amount', 'sequence'} & vals.keys()
            target = self.env['hr.employee.loan'].browse(vals.get('loan_id'))
            if calendar_changed and (
                (target and target.state not in ('draft', 'submitted'))
                or self.filtered(lambda row: row.loan_id.state not in ('draft', 'submitted'))
            ):
                raise ValidationError(_('El calendario de un préstamo aprobado se conserva.'))
            if 'state' in vals and self.filtered(
                lambda row: row.state != vals['state'] and (
                    row.state not in ('pending', 'scheduled') or vals['state'] not in ('pending', 'scheduled')
                )
            ):
                raise ValidationError(_('Conserve el estado de las cuotas y use el flujo de abonos.'))
        return super().write(vals)

    @api.model_create_multi
    def create(self, vals_list):
        defaults = self.default_get(['loan_id', 'paid_amount', 'state', 'payroll_id', 'payroll_line_id'])
        for vals in vals_list:
            effective = dict(defaults, **vals)
            if (effective.get('paid_amount') or effective.get('payroll_id') or effective.get('payroll_line_id')
                    or effective.get('state') in ('paid', 'deducted')):
                raise AccessError(_('Las cuotas se crean sin abonos. Use el registro de movimientos.'))
            loan = self.env['hr.employee.loan'].browse(effective.get('loan_id'))
            if not self.env.su and loan and loan.state not in ('draft', 'submitted'):
                raise ValidationError(_('El calendario de un préstamo aprobado se conserva.'))
        return super().create(vals_list)

    @api.ondelete(at_uninstall=False)
    def _unlink_except_loan_history(self):
        if self.filtered(lambda row: row.paid_amount or row.loan_id.state not in ('draft', 'submitted')):
            raise ValidationError(_('Conserve las cuotas aprobadas o con abonos efectivos.'))

    def _velatek_apply_installment_payment(self, amount, date, line=None, reference=None):
        self.ensure_one()
        loan = self.loan_id
        loan.check_access('write')
        currency = loan.currency_id
        amount = currency.round(amount)
        if line is not None:
            payroll = line.payroll_id
            if (payroll.is_test or payroll.state != 'closed' or line.employee_id != loan.employee_id
                    or line.contract_id != loan.contract_id or payroll.company_id != loan.company_id
                    or (loan.disbursement_date and date < loan.disbursement_date)):
                raise ValidationError(_('El descuento requiere una planilla oficial cerrada del mismo empleado y contrato.'))
            key = f'payroll:{payroll.id}:{self.id}'
            prior = loan.operation_ids.filtered(lambda event: event.operation_key == key)
            if prior:
                if currency.compare_amounts(prior.amount, amount):
                    raise ValidationError(_('La cuota ya se aplicó a esta planilla por un importe diferente.'))
                return
        if (loan.state != 'active' or self.state not in ('pending', 'scheduled')
                or currency.compare_amounts(amount, 0) <= 0
                or currency.compare_amounts(amount, self.remaining_amount) > 0):
            raise ValidationError(_('El abono debe ser positivo y no exceder el saldo de una cuota activa.'))
        paid = currency.round(self.paid_amount + amount)
        vals = {'paid_amount': paid, 'payment_date': date}
        if currency.is_zero(self.amount - paid):
            vals['state'] = 'paid'
        if line is not None:
            vals.update(payroll_id=payroll.id, payroll_line_id=line.id)
            loan._velatek_record_loan_operation(
                'payroll', amount, date, payroll.name, key, installment_id=self.id,
                payroll_id=payroll.id, payroll_line_id=line.id, move_id=payroll.sudo().ledger_move_id.id,
                interest_amount=loan._velatek_interest_for_payment(amount),
            )
        elif reference:
            vals['notes'] = '%s\n%s' % (self.notes or '', _('Abono extraordinario %s', reference))
        self.with_context(velatek_loan_operation=LOAN_TOKEN).write(vals)
        loan._compute_balances()
        if loan.state == 'active' and currency.is_zero(loan.remaining_balance):
            loan._velatek_loan_write({'state': 'paid'})


class HrPayrollLineLoanOperation(models.Model):
    _inherit = 'hr.payroll.line'

    def _velatek_check_loan_deductions(self):
        self.ensure_one()
        payroll = self.payroll_id
        installments = self.loan_installment_ids
        currency = self.currency_id
        if any(
            row.loan_id.state != 'active' or row.state not in ('pending', 'scheduled')
            or row.loan_id.employee_id != self.employee_id or row.loan_id.contract_id != self.contract_id
            or row.loan_id.company_id != payroll.company_id or row.loan_id.is_salary_advance
            or not payroll.date_start <= row.scheduled_date <= payroll.date_end
            for row in installments
        ) or currency.compare_amounts(sum(installments.mapped('remaining_amount')), self.loan_deduction_amount):
            raise ValidationError(_('Revise el importe y las cuotas de préstamo de %s.', self.employee_id.name))
        managed = installments.loan_id.filtered('managed_loan')
        if not managed:
            return
        if any(not loan.approval_reference or not loan.signed_contract_document for loan in managed):
            raise ValidationError(_('Falta la autorización firmada de un préstamo de %s.', self.employee_id.name))
        if payroll.company_id.country_id.code == 'SV' and any(
            not (loan.loan_type_id.payroll_legal_reference or '').strip() for loan in managed
        ):
            raise ValidationError(_('Revise el fundamento para el descuento salarial de %s.', self.employee_id.name))
        limit = min(loan.loan_type_id.max_capacity_percentage or 30.0 for loan in managed)
        capacity = self.period_wage * limit / 100.0
        if currency.compare_amounts(self.loan_deduction_amount, capacity) > 0:
            raise ValidationError(_('Las cuotas de %s superan la capacidad configurada para este período.', self.employee_id.name))
