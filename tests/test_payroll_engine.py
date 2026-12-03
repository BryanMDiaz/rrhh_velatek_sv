from datetime import timedelta
from types import SimpleNamespace

from odoo import Command
from odoo.exceptions import ValidationError
from odoo.tests import TransactionCase, tagged


@tagged('post_install', '-at_install', 'velatek_payroll_engine')
class TestVelatekPayrollEngine(TransactionCase):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.employee = cls.env['hr.employee'].create({'name': 'Empleado QA motor'})
        cls.contract = cls.env['hr.contract'].create({
            'name': 'Contrato QA motor', 'employee_id': cls.employee.id, 'state': 'open',
            'contract_type_id': cls.env.ref('hr.contract_type_permanent').id,
            'date_start': '2026-01-01', 'wage': 1000, 'velatek_payment_frequency': 'biweekly',
            'resource_calendar_id': cls.env.company.resource_calendar_id.id, 'velatek_work_schedule_type': 'full_time',
        })

    def _payroll(self, *, is_test=False):
        return self.env['hr.payroll'].create({
            'name': 'Ajuste QA motor', 'date_start': '2026-11-01', 'date_end': '2026-11-15',
            'payment_frequency': 'biweekly', 'payroll_type': 'adjustment', 'is_test': is_test,
            'adjustment_reason': 'Ajuste autorizado para QA',
            'line_ids': [Command.create({
                'employee_id': self.employee.id, 'contract_id': self.contract.id,
                'remuneration_mode': 'fixed', 'base_wage': 1000, 'period_wage': 500, 'days_to_pay': 15,
            })],
        })

    def _assignment(self, code, kind, value, **extra):
        concept = self.env['hr.incident.concept'].create({
            'name': code, 'code': code, 'payroll_kind': kind, 'payroll_value': value, **extra,
        })
        assignment = self.env['hr.payroll.concept.assignment'].create({
            'contract_id': self.contract.id, 'concept_id': concept.id, 'payroll_type': 'adjustment',
            'date_from': '2026-11-01', 'reference': code,
        })
        assignment.action_approve()
        return assignment

    def test_independent_bases_and_historical_snapshot(self):
        earning = self._assignment('QA-PENSION', 'earning', 100, affects_isss=False, affects_afp=True, affects_isr=False)
        self._assignment('QA-DEDUCTION', 'deduction', 25)
        self._assignment('QA-EMPLOYER', 'contribution', 10)
        payroll = self._payroll(is_test=True)
        payroll.action_compute()
        line = payroll.line_ids
        self.assertEqual((line.isss_taxable_base, line.afp_taxable_base, line.isr_taxable_base), (500, 600, 500))
        self.assertEqual(line.isss_employee_amount, 15)
        self.assertEqual(line.afp_employee_amount, 43.50)
        self.assertEqual((line.isss_employer_amount, line.afp_employer_amount, line.concept_employer_amount), (37.50, 52.50, 10))
        self.assertEqual(line.income_tax_amount, 25.48)
        self.assertEqual(line.net_before_advance, 491.02)
        self.assertEqual(line.formula_snapshot['isr_subject_base'], 441.50)

        payroll.action_validate()
        payroll.action_close()
        snapshot = line.formula_snapshot
        earning.concept_id.payroll_value = 200
        line._compute_preliminary_totals()
        self.assertEqual(line.formula_snapshot, snapshot)
        self.assertEqual(line.net_before_advance, 491.02)

    def test_one_time_concept_is_reserved_and_released_on_draft(self):
        assignment = self._assignment('QA-ONCE', 'earning', 50)
        payroll = self._payroll()
        payroll.action_compute()
        payroll.action_validate()
        reservation = self.env['hr.payroll.concept.reservation'].search([('assignment_id', '=', assignment.id)])
        self.assertTrue(reservation.active)
        second = self._payroll()
        second.action_compute()
        self.assertFalse(second.line_ids.concept_snapshot)
        payroll.action_draft()
        self.assertFalse(reservation.active)
        second.action_compute()
        self.assertEqual(second.line_ids.concept_snapshot[0]['amount'], 50)

    def test_review_posting_and_authorized_unpaid_reversal(self):
        company = self.env.company
        accounts = self.env['account.account']
        for key, code, kind in (
            ('expense', '999981', 'expense'), ('employer', '999982', 'expense'),
            ('payable', '999983', 'liability_current'), ('isss', '999984', 'liability_current'),
            ('afp', '999985', 'liability_current'), ('isr', '999986', 'liability_current'),
        ):
            account = accounts.create({
                'name': key, 'code': code, 'account_type': kind,
                'company_ids': [Command.set(company.ids)], 'reconcile': key == 'payable',
            })
            company[f'payroll_{key}_account_id'] = account
        company.payroll_journal_id = self.env['account.journal'].create({
            'name': 'Nómina QA', 'code': 'NQA', 'type': 'general', 'company_id': company.id,
        })
        plan = self.env['account.analytic.plan'].create({'name': 'Distribución de nómina QA'})
        analytic = self.env['account.analytic.account']
        center_a, center_b = analytic.create([
            {'name': 'Centro A', 'company_id': company.id, 'plan_id': plan.id},
            {'name': 'Centro B', 'company_id': company.id, 'plan_id': plan.id},
        ])
        distribution = {str(center_a.id): 60, str(center_b.id): 40}
        self.contract.velatek_analytic_distribution = distribution
        payroll = self._payroll()
        payroll.action_compute()
        with self.assertRaises(ValidationError):
            payroll.action_validate()
        payroll.action_request_review()
        self.assertEqual(payroll.processing_stage, 'review')
        payroll.action_validate()
        self.contract.velatek_analytic_distribution = {str(center_b.id): 100}
        company.fiscalyear_lock_date = payroll.date_end
        with self.assertRaises(ValidationError):
            payroll.action_post_payroll_ledger()
        self.assertFalse(payroll.ledger_move_id)
        payroll.action_draft()
        payroll.ledger_accounting_date = payroll.date_end + timedelta(days=1)
        self.contract.velatek_analytic_distribution = distribution
        payroll.action_compute()
        payroll.action_request_review()
        payroll.action_validate()
        self.contract.velatek_analytic_distribution = {str(center_b.id): 100}
        payroll.action_post_payroll_ledger()
        self.assertEqual(payroll.processing_stage, 'posted')
        move = payroll.ledger_move_id
        self.assertEqual(move.velatek_payroll_id, payroll)
        self.assertEqual(move.velatek_payroll_move_kind, 'original')
        self.assertEqual(move.date, payroll.ledger_accounting_date)
        self.assertTrue(all(row.analytic_distribution == distribution for row in move.line_ids.filtered('debit')))
        self.assertTrue(all(not row.analytic_distribution for row in move.line_ids.filtered('credit')))
        with self.assertRaises(ValidationError):
            payroll.action_post_payroll_ledger()
        self.assertEqual(self.env['account.move'].search_count([
            ('velatek_payroll_id', '=', payroll.id), ('velatek_payroll_move_kind', '=', 'original'),
        ]), 1)
        self.assertTrue(company.currency_id.is_zero(sum(payroll.ledger_move_id.line_ids.mapped('balance'))))
        with self.assertRaises(ValidationError):
            payroll.action_close()
        with self.assertRaises(ValidationError):
            payroll.action_cancel()
        payroll.action_reverse_payroll_ledger()
        self.assertEqual(payroll.processing_stage, 'reversed')
        self.assertEqual(payroll.ledger_reversal_id.state, 'posted')
        self.assertEqual(payroll.ledger_reversal_id.reversed_entry_id, payroll.ledger_move_id)
        self.assertEqual(payroll.ledger_reversal_id.velatek_payroll_move_kind, 'reversal')
        self.assertEqual(payroll.ledger_reversal_id.velatek_payroll_id, payroll)
        self.assertGreater(payroll.ledger_reversal_id.date, company.fiscalyear_lock_date)

        settled = self._payroll()
        settled.ledger_accounting_date = payroll.ledger_accounting_date
        settled.action_compute()
        settled.action_request_review()
        settled.action_validate()
        settled.action_post_payroll_ledger()
        bank_account = accounts.create({
            'name': 'Banco QA nómina', 'code': '999987', 'account_type': 'asset_cash',
            'company_ids': [Command.set(company.ids)],
        })
        bank = self.env['account.journal'].create({
            'name': 'Banco QA nómina', 'code': 'BQA', 'type': 'bank',
            'default_account_id': bank_account.id, 'company_id': company.id,
        })
        for index, amount in enumerate((100, settled.payment_pending_amount - 100), 1):
            transaction = self.env['account.bank.statement.line'].create({
                'journal_id': bank.id, 'payment_ref': f'Nómina QA {index}', 'amount': -amount,
                'date': settled.ledger_accounting_date,
                'counterpart_account_id': company.payroll_payable_account_id.id,
            })
            self.env['hr.payroll.payment.fiscal.wizard'].create({
                'payroll_id': settled.id, 'fiscal_date': transaction.date, 'payment_date': transaction.date,
                'register_payment': True, 'payment_result': 'paid', 'bank_line_id': transaction.id,
                'amount': amount, 'reference': transaction.payment_ref, 'proof': b'UUE=',
            }).action_register()
            if index == 1:
                self.assertGreater(settled.payment_pending_amount, 0)
                self.assertEqual(settled.payment_tracking, 'partial')
        self.assertTrue(all(settled._velatek_payable_lines().mapped('reconciled')))
        self.assertEqual(settled.payment_pending_amount, 0)
        with self.assertRaises(ValidationError), self.cr.savepoint():
            settled._velatek_payable_lines().remove_move_reconcile()
        with self.assertRaises(ValidationError):
            settled.action_reverse_payroll_ledger()
        settled.action_close()
        self.assertEqual(settled.processing_stage, 'closed')


    def test_special_period_isr_uses_monthly_equivalent(self):
        table = self.env['hr.sv.isr.table']
        args = ('2026-11-15', self.env.company)
        tax, _bracket, applied_table, factor = table.calculate_period_isr(300, *args, 'fourteen_days')
        self.assertEqual(applied_table.payment_frequency, 'monthly')
        self.assertEqual(factor, 14 / 30)
        self.assertEqual(tax, 12.58)
        self.assertEqual(table.calculate_period_isr(300, *args, 'other', period_days=14)[0], tax)
        self.assertEqual(table.calculate_period_isr(509.54, *args, 'weekly')[0], 72.15)
        self.assertEqual(table.calculate_period_isr(550.01, *args, 'monthly')[0], 17.67)
        with self.assertRaises(ValidationError):
            table.calculate_period_isr(300, *args, 'other')

    def test_bonus_cannot_enter_twice_with_the_same_authorization(self):
        line = self._payroll(is_test=True).line_ids
        entry = {'category': 'bonus', 'kind': 'earning', 'amount': 40, 'name': 'Bono QA',
                 'concept': 1, 'reference': '  ACTA  25 '}
        incidence = SimpleNamespace(incident_type='bonus', authorization_reference='acta 25')
        allocation = SimpleNamespace(incident_id=incidence, allocated_amount=40)
        with self.assertRaises(ValidationError):
            line._velatek_check_earning_sources([entry], [allocation])
        incidence.authorization_reference = ''
        with self.assertRaises(ValidationError):
            line._velatek_check_earning_sources([entry], [allocation])
        incidence.authorization_reference = 'acta 26'
        line._velatek_check_earning_sources([entry], [allocation])
