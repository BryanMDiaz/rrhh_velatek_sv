from datetime import date

from odoo.exceptions import AccessError, ValidationError
from odoo.tests import TransactionCase, tagged
from odoo.tests.common import new_test_user


@tagged('post_install', '-at_install', 'velatek_legal_parameters')
class TestLegalParameters(TransactionCase):
    def test_future_isss_version_preserves_closed_payroll(self):
        company = self.env.company
        manager = new_test_user(self.env, login='legal_qa_manager', groups='hr.group_hr_manager',
                                company_id=company.id)
        catalog = self.env['hr.sv.social.security.parameter'].with_user(manager)
        original = self.env.ref('rrhh_velatek_sv.isss_parameter_default').with_user(manager)
        payroll = self.env['hr.payroll'].create({
            'name': 'QA historial legal', 'date_start': '2026-11-01', 'date_end': '2026-11-15',
            'payment_frequency': 'biweekly',
            'payroll_type': 'adjustment', 'adjustment_reason': 'Ajuste oficial de prueba',
        })
        employee = self.env['hr.employee'].create({'name': 'QA historial legal'})
        contract = self.env['hr.contract'].create({
            'name': 'QA historial legal', 'employee_id': employee.id, 'date_start': '2026-01-01',
            'wage': 900, 'state': 'open', 'velatek_payment_frequency': 'biweekly',
            'velatek_remuneration_mode': 'fixed',
            'contract_type_id': self.env['hr.contract.type'].create({'name': 'Tiempo completo QA'}).id,
            'resource_calendar_id': company.resource_calendar_id.id, 'velatek_work_schedule_type': 'full_time',
        })
        line = self.env['hr.payroll.line'].create({
            'payroll_id': payroll.id, 'employee_id': employee.id, 'contract_id': contract.id,
            'base_wage': 900, 'period_wage': 450, 'remuneration_mode': 'fixed', 'days_to_pay': 15,
        })
        payroll.action_compute()
        payroll.action_validate()
        payroll.action_close()
        snapshot = line.formula_snapshot
        original_amount = line.isss_employee_amount
        self.assertAlmostEqual(original_amount, 13.50)

        with self.assertRaises(AccessError):
            original.employee_rate = 4
        data = {
            'name': 'ISSS futuro QA', 'company_id': False, 'date_from': '2027-01-01',
            'employee_rate': 4, 'legal_reference': 'Norma de prueba', 'legal_authorization': 'QA-001',
        }
        draft = catalog.create(data)
        self.assertFalse(draft.active)
        self.assertEqual(catalog.get_active_parameter(date(2027, 1, 1), company), original.sudo())
        overlapping = catalog.create(dict(data, date_from='2026-11-01'))
        with self.assertRaises(ValidationError):
            overlapping.action_authorize_legal()
        draft.action_authorize_legal()
        self.assertEqual(original.date_to, date(2026, 12, 31))
        self.assertEqual(catalog.get_active_parameter(date(2027, 1, 1), company), draft.sudo())
        self.assertEqual(catalog.get_active_parameter(date(2026, 11, 15), company), original.sudo())
        self.assertEqual(line.formula_snapshot, snapshot)
        self.assertEqual(line.isss_employee_amount, original_amount)

    def test_authorized_isr_brackets_remain_immutable(self):
        manager = new_test_user(self.env, login='legal_qa_isr', groups='hr.group_hr_manager')
        table = self.env.ref('rrhh_velatek_sv.isr_table_monthly').with_user(manager)
        with self.assertRaises(ValidationError):
            table.bracket_ids[0].rate = 11

    def test_calendar_selects_recurring_and_paschal_holidays(self):
        legal = self.env['hr.sv.legal.policy']
        self.assertTrue(legal._national_holiday(date(2026, 4, 2), self.env.company))
        self.assertTrue(legal._national_holiday(date(2026, 9, 15), self.env.company))
        self.assertFalse(legal._national_holiday(date(2026, 9, 16), self.env.company))


    def test_first_isr_recalculation_uses_versioned_brackets(self):
        company = self.env.company
        day = date(2026, 6, 30)
        frequency = self.env['hr.sv.legal.policy']._isr_recalculation_frequency(day, company)
        table = self.env['hr.sv.isr.table'].get_active_table(day, company, frequency)
        self.assertEqual(frequency, 'recalc_first')
        self.assertEqual(table.calculate_isr(3300, currency=company.currency_id)[0], 0)
        self.assertAlmostEqual(table.calculate_isr(4000, currency=company.currency_id)[0], 176.20)
