from collections import defaultdict
from datetime import timedelta
from math import isfinite

from odoo import _, api, Command, fields, models
from odoo.exceptions import AccessError, ValidationError

from ..operational_security import MANAGER, RESPONSIBLE, require_group
from ...compatibility import CONTRACT_MODEL


LEDGER_FIELDS = {'ledger_required', 'review_requested', 'ledger_move_id', 'ledger_reversal_id', 'ledger_payable_account_id', 'ledger_analytic_snapshot'}
LEDGER_TOKEN = object()


class ResCompany(models.Model):
    _inherit = 'res.company'

    payroll_journal_id = fields.Many2one('account.journal', string='Diario de nómina', check_company=True, domain="[('type', '=', 'general')]")
    payroll_expense_account_id = fields.Many2one('account.account', string='Gasto salarial', check_company=True)
    payroll_payable_account_id = fields.Many2one('account.account', string='Remuneraciones por pagar', check_company=True)
    payroll_isss_account_id = fields.Many2one('account.account', string='ISSS por pagar', check_company=True)
    payroll_afp_account_id = fields.Many2one('account.account', string='AFP por pagar', check_company=True)
    payroll_isr_account_id = fields.Many2one('account.account', string='ISR por pagar', check_company=True)
    payroll_other_account_id = fields.Many2one('account.account', string='Otras deducciones por pagar', check_company=True)
    payroll_loan_account_id = fields.Many2one('account.account', string='Cuenta de préstamos a empleados', check_company=True)
    payroll_loan_interest_account_id = fields.Many2one('account.account', string='Ingreso por intereses de préstamos', check_company=True)
    payroll_advance_account_id = fields.Many2one('account.account', string='Cuenta de anticipos salariales', check_company=True)
    payroll_employer_account_id = fields.Many2one('account.account', string='Gasto de aportes patronales', check_company=True)


class HrContractPayrollAnalytic(models.Model):
    _inherit = CONTRACT_MODEL

    velatek_analytic_distribution = fields.Json(string='Distribución analítica de nómina')


class HrPayrollLedger(models.Model):
    _inherit = 'hr.payroll'

    ledger_required = fields.Boolean(string='Flujo contable requerido', readonly=True, copy=False)
    ledger_accounting_date = fields.Date(string='Fecha contable', copy=False)
    ledger_analytic_snapshot = fields.Json(string='Distribución aprobada', readonly=True, copy=False)
    adjustment_reason = fields.Text(string='Motivo de la planilla extraordinaria')
    adjusted_payroll_id = fields.Many2one(
        'hr.payroll', string='Planilla de referencia', copy=False, check_company=True, ondelete='restrict',
    )
    review_requested = fields.Boolean(string='En revisión', readonly=True, copy=False)
    ledger_move_id = fields.Many2one(
        'account.move', string='Asiento de nómina', readonly=True, copy=False, check_company=True, ondelete='restrict', index=True,
    )
    ledger_reversal_id = fields.Many2one(
        'account.move', string='Asiento de reversión', readonly=True, copy=False, check_company=True, ondelete='restrict',
    )
    processing_stage = fields.Selection([
        ('draft', 'Borrador'), ('computed', 'Calculada'), ('review', 'En revisión'),
        ('approved', 'Aprobada'), ('posted', 'Contabilizada'), ('paid', 'Pagada'),
        ('closed', 'Cerrada'), ('cancelled', 'Cancelada'), ('reversed', 'Revertida'),
    ], compute='_compute_processing_stage', string='Etapa')

    def init(self):
        super().init()
        self.env.cr.execute("""
            CREATE UNIQUE INDEX IF NOT EXISTS hr_payroll_original_move_unique
                ON hr_payroll (ledger_move_id) WHERE ledger_move_id IS NOT NULL
        """)
        self.env.cr.execute("""
            CREATE UNIQUE INDEX IF NOT EXISTS hr_payroll_reversal_move_unique
                ON hr_payroll (ledger_reversal_id) WHERE ledger_reversal_id IS NOT NULL
        """)

    @api.depends('state', 'review_requested', 'ledger_move_id.state', 'ledger_reversal_id', 'payment_tracking')
    def _compute_processing_stage(self):
        for payroll in self:
            stage = payroll.state
            if stage == 'computed' and payroll.review_requested:
                stage = 'review'
            if stage == 'validated':
                stage = 'approved'
                if payroll.ledger_move_id.sudo().state == 'posted':
                    stage = 'paid' if payroll.sudo().payment_tracking == 'paid' else 'posted'
            if stage == 'cancelled' and payroll.ledger_reversal_id:
                stage = 'reversed'
            payroll.processing_stage = stage

    @api.model_create_multi
    def create(self, vals_list):
        if any(LEDGER_FIELDS.intersection(vals) for vals in vals_list) or any(
            f'default_{field}' in self.env.context for field in LEDGER_FIELDS
        ):
            raise AccessError(_('Use las acciones de revisión y contabilización de la planilla.'))
        payrolls = super().create(vals_list)
        payrolls.filtered(lambda p: not p.is_test and p.company_id.sudo().payroll_journal_id)._velatek_write_ledger(
            {'ledger_required': True}
        )
        return payrolls

    def _operational_metadata_fields(self):
        return super()._operational_metadata_fields() | LEDGER_FIELDS

    def _velatek_write_ledger(self, vals):
        return self.with_context(velatek_payroll_ledger=LEDGER_TOKEN)._write_operational_values(vals, from_workflow=True)

    def _write_operational_values(self, vals, *, from_workflow=False):
        trusted = self.env.context.get('velatek_payroll_ledger') is LEDGER_TOKEN
        if LEDGER_FIELDS.intersection(vals) and not (from_workflow and trusted):
            raise AccessError(_('Use las acciones de revisión y contabilización de la planilla.'))
        financial = 'line_ids' in vals or bool({
            'company_id', 'payroll_type', 'payment_frequency', 'prepayroll_id', 'date_start', 'date_end',
            'adjustment_reason', 'adjusted_payroll_id', 'ledger_accounting_date',
        } & vals.keys())
        if financial and self.filtered('review_requested'):
            raise ValidationError(_('Devuelva la planilla a borrador antes de cambiar el cálculo revisado.'))
        if vals.get('state') in ('draft', 'cancelled') and self.filtered(
            lambda p: p.ledger_move_id and not (trusted and vals.get('ledger_reversal_id'))
        ):
            raise ValidationError(_('Use la reversión contable autorizada para anular una planilla contabilizada.'))
        if vals.get('state') == 'closed':
            for payroll in self.filtered('ledger_required'):
                payable = payroll.sudo()._velatek_payable_lines()
                if (payroll.ledger_move_id.sudo().state != 'posted'
                        or not payroll.currency_id.is_zero(payroll.payment_pending_amount)
                        or any(not row.reconciled for row in payable)):
                    raise ValidationError(_('Contabilice y concilie el pago completo antes de cerrar la planilla.'))
        if vals.get('state') in ('draft', 'cancelled'):
            if self.line_ids:
                self.env['hr.payroll.concept.reservation'].sudo().search([
                    ('payroll_line_id', 'in', self.line_ids.ids), ('active', '=', True),
                ]).write({'active': False})
            vals = dict(vals, review_requested=False)
            if not self.ledger_move_id:
                vals['ledger_analytic_snapshot'] = False
        if vals.get('state') == 'validated' and self.filtered('ledger_required'):
            require_group(self, MANAGER)
            vals = dict(vals, approved_by_id=self.env.uid)
        if vals.get('company_id'):
            company = self.env['res.company'].browse(vals['company_id']).sudo()
            if self.filtered(lambda p: p.company_id != company and p.ledger_required != bool(company.payroll_journal_id and not p.is_test)):
                raise ValidationError(_('Cree una planilla para la compañía de destino con su configuración contable.'))
        return super()._write_operational_values(vals, from_workflow=from_workflow)

    def action_compute(self):
        if self.filtered('review_requested'):
            raise ValidationError(_('Devuelva la planilla a borrador antes de recalcular.'))
        return super().action_compute()

    def action_request_review(self):
        require_group(self, RESPONSIBLE)
        self._velatek_lock_payroll_operation()
        if self.filtered(lambda p: p.state != 'computed' or p.review_requested or not p.line_ids):
            raise ValidationError(_('Calcule una planilla con empleados antes de enviarla a revisión.'))
        for payroll in self:
            payroll._velatek_write_ledger({
                'review_requested': True, 'ledger_analytic_snapshot': payroll._velatek_analytic_snapshot(),
            })

    def action_validate(self):
        if self.filtered('ledger_required'):
            require_group(self, MANAGER)
            if self.filtered(lambda p: p.ledger_required and not p.review_requested):
                raise ValidationError(_('Envíe la planilla a revisión antes de aprobarla.'))
            if self.filtered(lambda p: p.ledger_required and p.payroll_type in (
                'extraordinary', 'complementary', 'adjustment', 'retroactive',
            ) and not (p.adjustment_reason or '').strip()):
                raise ValidationError(_('Documente el motivo antes de aprobar la planilla extraordinaria o de ajuste.'))
        return super().action_validate()

    @api.constrains('adjusted_payroll_id', 'company_id', 'date_start', 'payroll_type')
    def _check_adjusted_payroll(self):
        for payroll in self.filtered('adjusted_payroll_id'):
            original = payroll.adjusted_payroll_id
            if (payroll.payroll_type not in ('extraordinary', 'complementary', 'adjustment', 'retroactive')
                    or original == payroll or original.state != 'closed' or original.is_test
                    or original.company_id != payroll.company_id or original.date_end >= payroll.date_start):
                raise ValidationError(_('La referencia debe ser una planilla oficial cerrada de la misma compañía y de un período anterior.'))


    def _velatek_require_accounting(self):
        require_group(self, MANAGER)
        if not self.env.su and not self.env.user.has_group('account.group_account_user'):
            raise AccessError(_('La operación requiere permisos de Contabilidad y de administración de RRHH.'))

    def _velatek_analytic_snapshot(self):
        self.ensure_one()
        snapshot = {}
        analytic = self.env['account.analytic.account'].sudo()
        for line in self.line_ids:
            contract = line.contract_id.sudo()
            distribution = contract.velatek_analytic_distribution or {}
            if not distribution and contract.velatek_analytic_account_id:
                distribution = {str(contract.velatek_analytic_account_id.id): 100}
            if not isinstance(distribution, dict):
                raise ValidationError(_('La distribución analítica del contrato debe ser un mapa de cuentas y porcentajes.'))
            totals = defaultdict(float)
            normalized = {}
            for key, percentage in distribution.items():
                parts = key.split(',') if isinstance(key, str) else []
                if (not parts or any(not part.isascii() or not part.isdecimal() or len(part) > 10 for part in parts)
                        or not isinstance(percentage, (int, float)) or isinstance(percentage, bool)
                        or not isfinite(percentage) or not 0 < percentage <= 100):
                    raise ValidationError(_('Revise los porcentajes y las cuentas de la distribución analítica.'))
                ids = [int(part) for part in parts]
                accounts = analytic.browse(ids).exists()
                allowed = accounts.filtered_domain([('active', '=', True), *analytic._check_company_domain(self.company_id)])
                if len(allowed) != len(ids):
                    raise ValidationError(_('Use cuentas analíticas vigentes y habilitadas para la compañía de la planilla.'))
                plans = accounts.root_plan_id
                if len(plans) != len(ids):
                    raise ValidationError(_('Use una cuenta de cada plan analítico por combinación.'))
                normalized_key = ','.join(map(str, sorted(ids)))
                normalized[normalized_key] = normalized.get(normalized_key, 0) + percentage
                for plan in plans:
                    totals[plan.id] += percentage
            if any(abs(total - 100) > 0.0001 for total in totals.values()):
                raise ValidationError(_('La distribución debe sumar 100 % por cada plan analítico.'))
            snapshot[str(line.id)] = normalized
        return snapshot

    def _velatek_check_ledger_date(self, accounting_date, journal):
        self.ensure_one()
        locks = self.company_id._get_violated_lock_dates(accounting_date, False, journal)
        if locks:
            raise ValidationError(_('La fecha contable %s pertenece a un período cerrado.', accounting_date))

    def _velatek_ledger_entries(self):
        self.ensure_one()
        company = self.company_id
        amounts = defaultdict(float)
        currency = company.currency_id

        def book(account, balance, label, distribution=None):
            balance = currency.round(balance)
            if currency.is_zero(balance):
                return
            if not account or account.deprecated or not account.filtered_domain(account._check_company_domain(company)):
                raise ValidationError(_('Configure una cuenta vigente para %s.', label))
            amounts[account.id, label, tuple(sorted((distribution or {}).items()))] += balance

        analytics = self.ledger_analytic_snapshot or {}
        for line in self.line_ids:
            distribution = analytics.get(str(line.id), {})
            earnings = currency.round(line.total_earned - line.absence_amount + line.outside_payment_amount)
            other = currency.round(line.deduction_amount + line.other_withholdings_amount)
            employer = currency.round(line.isss_employer_amount + line.afp_employer_amount + line.concept_employer_amount)
            for item in line.concept_snapshot or ():
                amount = item['amount']
                account = self.env['account.account'].browse(item['account'])
                kind = item['kind']
                if kind == 'earning':
                    book(account or company.payroll_expense_account_id, amount, item['name'], distribution)
                    earnings -= amount
                elif kind == 'deduction':
                    book(account or company.payroll_other_account_id, -amount, item['name'])
                else:
                    book(account, -amount, item['name'])
            book(company.payroll_expense_account_id, earnings, _('Remuneraciones'), distribution)
            book(company.payroll_employer_account_id, employer, _('Aportes patronales'), distribution)
            book(company.payroll_isss_account_id, -(line.isss_employee_amount + line.isss_employer_amount), _('ISSS'))
            book(company.payroll_afp_account_id, -(line.afp_employee_amount + line.afp_employer_amount), _('AFP'))
            book(company.payroll_isr_account_id, -line.income_tax_amount, _('ISR'))
            book(company.payroll_other_account_id, -other, _('Otras deducciones'))
            interest = sum(
                loan._velatek_interest_for_payment(sum(installments.mapped('remaining_amount')))
                for loan, installments in line.loan_installment_ids.grouped('loan_id').items()
            )
            book(company.payroll_loan_account_id, -(line.loan_deduction_amount - interest), _('Cuotas de préstamo'))
            book(company.payroll_loan_interest_account_id, -interest, _('Intereses de préstamos'))
            book(company.payroll_advance_account_id, -line.salary_advance_amount, _('Anticipos salariales'))
            book(company.payroll_payable_account_id, -line.total_to_settle, _('Remuneraciones por pagar'))

        entries = []
        for (account_id, label, distribution), amount in amounts.items():
            if not currency.is_zero(amount):
                entries.append({
                    'name': label, 'account_id': account_id, 'analytic_distribution': dict(distribution),
                    'debit': currency.round(max(0, amount)), 'credit': currency.round(max(0, -amount)),
                })
        if not entries or not currency.is_zero(sum(entry['debit'] - entry['credit'] for entry in entries)):
            raise ValidationError(_('El asiento de nómina está vacío o no cuadra. Revise la configuración y los importes aprobados.'))
        return entries

    def action_post_payroll_ledger(self):
        self.ensure_one()
        self._velatek_require_accounting()
        self._velatek_lock_payroll_operation()
        if self.is_test or not self.ledger_required or self.state != 'validated' or self.ledger_move_id:
            raise ValidationError(_('Solo puede contabilizar una planilla oficial aprobada sin asiento.'))
        company = self.company_id
        journal = company.payroll_journal_id
        payable = company.payroll_payable_account_id
        if not journal or journal.type != 'general' or journal.company_id != company or not payable.reconcile:
            raise ValidationError(_('Configure un diario de operaciones varias y una cuenta de remuneraciones conciliable.'))
        self._check_nonnegative_payable()
        accounting_date = self.ledger_accounting_date or self.date_end
        if accounting_date < self.date_end:
            raise ValidationError(_('La fecha contable debe ser igual o posterior al cierre del período de nómina.'))
        self._velatek_check_ledger_date(accounting_date, journal)
        if not self.ledger_analytic_snapshot:
            self._velatek_write_ledger({'ledger_analytic_snapshot': self._velatek_analytic_snapshot()})
        move = self.env['account.move'].with_company(company).with_context(velatek_payroll_ledger=LEDGER_TOKEN).create({
            'move_type': 'entry', 'journal_id': journal.id, 'company_id': company.id,
            'date': accounting_date, 'ref': _('Nómina: %s', self.name),
            'velatek_payroll_id': self.id, 'velatek_payroll_move_kind': 'original',
            'line_ids': [Command.create(entry) for entry in self._velatek_ledger_entries()],
        })
        move.action_post()
        if move.state != 'posted' or move.date != accounting_date:
            raise ValidationError(_('El asiento debe quedar contabilizado antes de continuar.'))
        self._velatek_write_ledger({'ledger_move_id': move.id, 'ledger_payable_account_id': payable.id})

    @api.constrains('ledger_move_id', 'ledger_reversal_id', 'company_id')
    def _check_ledger_links(self):
        for payroll in self:
            original, reversal = payroll.sudo().ledger_move_id, payroll.sudo().ledger_reversal_id
            for move, kind in ((original, 'original'), (reversal, 'reversal')):
                if move and (move.state != 'posted' or move.company_id != payroll.company_id
                             or move.velatek_payroll_id != payroll or move.velatek_payroll_move_kind != kind):
                    raise ValidationError(_('El asiento contabilizado debe identificar esta planilla y el tipo de movimiento.'))
            if reversal and reversal.reversed_entry_id != original:
                raise ValidationError(_('La reversión debe corresponder al asiento original de la planilla.'))

    def _velatek_payable_lines(self):
        # Locate the original payroll credit by its posting account snapshot.
        return self.ledger_move_id.line_ids.filtered(
            lambda item: item.credit > 0 and item.account_id == self.ledger_payable_account_id,
        )

    def _velatek_apply_bank_payment(self, bank_line):
        self._velatek_require_accounting()
        payable_lines = self._velatek_payable_lines()
        counterpart = bank_line.move_id.line_ids.filtered(
            lambda item: item.account_id == payable_lines.account_id and item.amount_residual > 0,
        )
        currency = self.currency_id
        if (not payable_lines or not counterpart
                or currency.compare_amounts(-sum(payable_lines.mapped('amount_residual')), self.payment_pending_amount)
                or currency.compare_amounts(sum(counterpart.mapped('amount_residual')), -bank_line.amount)):
            raise ValidationError(_('Clasifique el egreso bancario en la cuenta de remuneraciones por pagar del asiento original.'))
        (payable_lines | counterpart).filtered(lambda item: not item.reconciled).reconcile()
        if (not all(counterpart.mapped('reconciled')) or currency.compare_amounts(
            -sum(payable_lines.mapped('amount_residual')), self.payment_pending_amount + bank_line.amount,
        )):
            raise ValidationError(_('La conciliación no coincide con la obligación pendiente.'))

    def action_reverse_payroll_ledger(self):
        self.ensure_one()
        self._velatek_require_accounting()
        for employee in self.line_ids.employee_id.sorted('id'):
            self.env.cr.execute('UPDATE hr_employee SET write_date = write_date WHERE id = %s', [employee.id])
        self._velatek_lock_payroll_operation()
        move = self.ledger_move_id
        if self.state != 'validated' or move.state != 'posted' or self.ledger_reversal_id or self.payment_verified_amount:
            raise ValidationError(_('Solo puede revertir una planilla contabilizada sin pagos aplicados.'))
        if self._velatek_payable_lines().filtered(lambda item: item.matched_debit_ids or item.matched_credit_ids):
            raise ValidationError(_('Deshaga primero la conciliación del asiento antes de solicitar la reversión.'))
        reversal_date = max(fields.Date.context_today(self), move.date)
        locks = self.company_id._get_violated_lock_dates(reversal_date, False, move.journal_id)
        if locks:
            reversal_date = max(day for day, _field in locks) + timedelta(days=1)
        self._velatek_check_ledger_date(reversal_date, move.journal_id)
        reversal = move.with_context(velatek_payroll_ledger=LEDGER_TOKEN)._reverse_moves(
            default_values_list=[{
                'date': reversal_date, 'ref': _('Reversión de nómina: %s', self.name),
                'velatek_payroll_id': self.id, 'velatek_payroll_move_kind': 'reversal',
            }],
            cancel=True,
        )
        if reversal.state != 'posted':
            reversal.action_post()
        if reversal.state != 'posted' or reversal.date != reversal_date:
            raise ValidationError(_('La reversión debe quedar contabilizada antes de anular la planilla.'))
        self._velatek_write_ledger({'ledger_reversal_id': reversal.id, 'state': 'cancelled'})

    ledger_payable_account_id = fields.Many2one(
        'account.account', string='Cuenta de pago contabilizada', readonly=True, copy=False, check_company=True, ondelete='restrict',
    )


class HrPayrollLedgerLine(models.Model):
    _inherit = 'hr.payroll.line'

    def _check_payroll_editable(self, payrolls=None):
        super()._check_payroll_editable(payrolls)
        records = payrolls if payrolls is not None else self.payroll_id
        if records.filtered('review_requested'):
            raise ValidationError(_('Devuelva la planilla a borrador antes de modificar las líneas en revisión.'))


class AccountMove(models.Model):
    _inherit = 'account.move'

    velatek_payroll_id = fields.Many2one(
        'hr.payroll', string='Planilla Velatek', readonly=True, copy=False, index=True,
        check_company=True, ondelete='restrict', groups='account.group_account_readonly',
    )
    velatek_payroll_move_kind = fields.Selection([
        ('original', 'Contabilización de nómina'), ('reversal', 'Reversión de nómina'),
    ], readonly=True, copy=False, groups='account.group_account_readonly')

    _sql_constraints = [
        ('velatek_payroll_kind_unique', 'unique(velatek_payroll_id, velatek_payroll_move_kind)',
         'Ya existe un asiento de este tipo para la planilla.'),
        ('velatek_payroll_link_complete',
         'check((velatek_payroll_id is null) = (velatek_payroll_move_kind is null))',
         'El asiento debe identificar tanto la planilla como el tipo de movimiento.'),
    ]

    def _check_velatek_link_write(self, vals):
        if {'velatek_payroll_id', 'velatek_payroll_move_kind'} & vals.keys() and (
            self.env.context.get('velatek_payroll_ledger') is not LEDGER_TOKEN
        ):
            raise AccessError(_('Vincule el asiento mediante el flujo contable de planilla.'))

    @api.model_create_multi
    def create(self, vals_list):
        self._check_velatek_link_write({
            key: self.env.context[f'default_{key}']
            for key in ('velatek_payroll_id', 'velatek_payroll_move_kind') if f'default_{key}' in self.env.context
        })
        for vals in vals_list:
            self._check_velatek_link_write(vals)
        return super().create(vals_list)

    def _check_velatek_ledger_move(self):
        if self.env.context.get('velatek_payroll_ledger') is not LEDGER_TOKEN and self and self.env['hr.payroll'].sudo().search_count([
            '|', ('ledger_move_id', 'in', self.ids), ('ledger_reversal_id', 'in', self.ids),
        ], limit=1):
            raise ValidationError(_('Gestione el asiento de nómina y su reversión desde la planilla.'))
        if self and self.env['hr.employee.loan.operation'].sudo().search_count([
            ('move_id', 'in', self.ids), ('kind', 'in', ('cash', 'disbursement')),
        ], limit=1):
            raise ValidationError(_('Este asiento respalda un movimiento efectivo de préstamo. Registre un ajuste contable separado.'))

    def write(self, vals):
        self._check_velatek_link_write(vals)
        if {'state', 'line_ids', 'date', 'journal_id', 'company_id'} & vals.keys():
            self._check_velatek_ledger_move()
        return super().write(vals)

    def _reverse_moves(self, default_values_list=None, cancel=False):
        self._check_velatek_ledger_move()
        return super()._reverse_moves(default_values_list=default_values_list, cancel=cancel)


class AccountMoveLine(models.Model):
    _inherit = 'account.move.line'

    @api.model_create_multi
    def create(self, vals_list):
        default_move = self.env.context.get('default_move_id')
        move_ids = {vals.get('move_id', default_move) for vals in vals_list}
        self.env['account.move'].browse([move for move in move_ids if move])._check_velatek_ledger_move()
        return super().create(vals_list)

    def write(self, vals):
        if {'debit', 'credit', 'balance', 'amount_currency', 'account_id', 'move_id', 'currency_id', 'partner_id', 'analytic_distribution'} & vals.keys():
            moves = self.move_id | self.env['account.move'].browse(vals.get('move_id'))
            moves._check_velatek_ledger_move()
        return super().write(vals)

    @api.ondelete(at_uninstall=False)
    def _unlink_except_velatek_ledger(self):
        self.move_id._check_velatek_ledger_move()


class AccountPartialReconcile(models.Model):
    _inherit = 'account.partial.reconcile'

    @api.ondelete(at_uninstall=False)
    def _unlink_except_velatek_payroll_payment(self):
        move_ids = (self.debit_move_id.move_id | self.credit_move_id.move_id).ids
        if move_ids and self.env['hr.payroll'].sudo().search_count([
            ('ledger_move_id', 'in', move_ids), ('payment_verified_amount', '>', 0),
        ], limit=1):
            raise ValidationError(_('La conciliación respalda un pago de nómina registrado. Tramite un ajuste autorizado.'))
