from odoo import fields
from odoo.exceptions import ValidationError
from odoo.tests import TransactionCase, tagged


@tagged('post_install', '-at_install', 'velatek_prepayroll_review')
class TestPrepayrollReview(TransactionCase):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.employee = cls.env['hr.employee'].create({'name': 'Empleado QA preplanilla'})
        cls.contract = cls.env['hr.contract'].create({
            'name': 'Contrato QA preplanilla', 'employee_id': cls.employee.id,
            'state': 'open', 'contract_type_id': cls.env.ref('hr.contract_type_permanent').id,
            'date_start': '2026-10-01', 'wage': 1000, 'velatek_payment_frequency': 'biweekly',
        })
        cls.env['hr.attendance'].create({
            'employee_id': cls.employee.id, 'check_in': '2026-11-03 14:00:00', 'check_out': '2026-11-03 22:00:00',
        })
        cls.loan = cls.env['hr.employee.loan'].create({
            'employee_id': cls.employee.id, 'contract_id': cls.contract.id,
            'loan_type_id': cls.env.ref('rrhh_velatek_sv.loan_type_personal').id,
            'state': 'active', 'principal_amount': 300, 'first_payment_date': '2026-11-15',
        })
        cls.installment = cls.env['hr.employee.loan.installment'].create({
            'loan_id': cls.loan.id, 'sequence': 1, 'scheduled_date': '2026-11-15', 'amount': 25,
        })

    def _new_period(self, **extra):
        return self.env['hr.prepayroll'].with_context(velatek_prepare_on_save=True).create({
            'name': 'Primera quincena QA', 'date_start': '2026-11-01', 'date_end': '2026-11-15',
            'payment_frequency': 'biweekly', **extra,
        })

    def test_ten_recalculations_preserve_results_and_sources(self):
        commission = self.env['hr.employee.incident'].create({
            'employee_id': self.employee.id, 'contract_id': self.contract.id, 'incident_type': 'commission',
            'date': '2026-11-10', 'amount': 35, 'authorization_reference': 'Ventas QA-001',
        })
        commission.action_submit()
        period = self._new_period(is_test=True)
        line = period.line_ids.filtered(lambda row: row.employee_id == self.employee)
        self.assertEqual(len(line), 1)
        self.assertEqual(line.commission_amount, 0)
        self.assertTrue(line.review_warning)
        commission.action_approve()
        line.action_recalculate()
        self.assertEqual(line.commission_amount, 35)
        self.assertEqual(line.worked_days_snapshot, 1)
        self.assertGreater(line.worked_hours_snapshot, 0)
        self.assertEqual(line.loan_installment_ids, self.installment)
        self.assertTrue(line.estimated_available)
        self.assertGreater(line.estimated_net, 0)

        def snapshot():
            return (
                line.id, tuple(line.allocation_ids.ids), line.period_wage, line.commission_amount,
                line.worked_days_snapshot, line.worked_hours_snapshot, line.loan_deduction_amount,
                line.estimated_isss, line.estimated_afp, line.estimated_isr, line.estimated_net,
                line.review_warning, line.allocation_ids.mapped('allocated_amount'),
            )

        original = snapshot()
        move_count = self.env['account.move'].search_count([])
        for _ in range(10):
            period.action_reload_sources()
            self.assertEqual(snapshot(), original)

        with self.assertRaises(ValidationError):
            period.action_generate_payroll()
        period.action_load_employees()
        period.action_validate()
        period.action_close()
        payroll = self.env['hr.payroll'].browse(period.action_generate_payroll()['res_id'])
        self.assertTrue(payroll.is_test)
        payroll.action_compute()
        payroll.action_validate()
        payroll.action_close()
        self.assertEqual(commission.state, 'approved')
        self.assertEqual(self.installment.state, 'pending')
        self.assertEqual(self.installment.paid_amount, 0)
        self.assertEqual(self.installment.remaining_amount, 25)
        self.assertEqual(self.env['account.move'].search_count([]), move_count)

    def test_manual_incident_defaults_follow_the_employee_and_period(self):
        period = self._new_period()
        line = period.line_ids.filtered(lambda row: row.employee_id == self.employee)
        action = line.action_open_manual_incident()
        self.assertEqual(action['res_model'], 'hr.employee.incident')
        self.assertEqual(action['context']['default_contract_id'], self.contract.id)
        self.assertEqual(action['context']['default_date'], fields.Date.to_date('2026-11-01'))
