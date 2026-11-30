from datetime import date

from odoo.exceptions import ValidationError
from odoo.tests import TransactionCase, tagged
from odoo.tests.common import new_test_user

from ..compatibility import CONTRACT_MODEL, CONTRACT_START, CONTRACT_END, ODOO_19


@tagged('post_install', '-at_install', 'velatek_compatibility')
class TestContractPayrollCompatibility(TransactionCase):
    def test_effective_salary_and_closed_contract(self):
        company = self.env['res.company'].create({
            'name': 'QA compatibilidad', 'currency_id': self.env.ref('base.USD').id,
        })
        env = self.env(context=dict(self.env.context, allowed_company_ids=[company.id]))
        employee = env['hr.employee'].create({'name': 'Empleado prueba', 'company_id': company.id})
        values = {
            'name': 'CON-QA', 'employee_id': employee.id, CONTRACT_START: '2026-01-01',
            CONTRACT_END: '2026-02-08', 'contract_type_id': env.ref('hr.contract_type_permanent').id,
            'resource_calendar_id': company.resource_calendar_id.id, 'wage': 408.80,
            'velatek_payment_frequency': 'biweekly', 'velatek_work_schedule_type': 'full_time',
            'velatek_remuneration_mode': 'fixed', 'state': 'close',
        }
        if ODOO_19:
            version = employee.version_id
            version.write(dict(values, date_version='2026-01-01'))
            next_version = employee.create_version({'date_version': date(2026, 2, 5), 'wage': 500})
            self.assertNotEqual(next_version, version)
        else:
            version = env[CONTRACT_MODEL].create(values)
            env['hr.contract.terms'].create({
                'contract_id': version.id,
                'effective_from': date(2026, 2, 5),
                'wage': 500,
                'calendar_id': company.resource_calendar_id.id,
                'reason': 'Cambio de salario para la prueba',
            })
        self.assertEqual(version._velatek_terms_on(date(2026, 2, 4))[0], 408.80)
        self.assertEqual(version._velatek_terms_on(date(2026, 2, 5))[0], 500)

        values = {
            'name': 'QA quincena', 'company_id': company.id, 'date_start': '2026-02-01',
            'date_end': '2026-02-15', 'payment_frequency': 'biweekly',
        }
        with self.assertRaises(ValidationError), self.cr.savepoint():
            env['hr.prepayroll'].create(dict(values, date_end='2026-02-01'))
        responsible = new_test_user(self.env, login='velatek-qa-responsable', groups='rrhh_velatek_sv.group_hr_responsible',
                                   company_id=company.id, company_ids=[(6, 0, [company.id])])
        prepayroll = env['hr.prepayroll'].with_user(responsible).create(values)
        prepayroll.action_load_employees()
        prepayroll.action_validate()
        prepayroll.sudo().action_close()
        payroll = env['hr.payroll'].browse(prepayroll.sudo().action_generate_payroll()['res_id'])
        payroll.action_compute()
        payroll.action_validate()
        payroll.action_close()
        self.assertEqual(len(payroll.line_ids), 1)
        self.assertEqual(payroll.line_ids.worked_days, 8)
        self.assertEqual(payroll.line_ids.period_wage, 121.17)
        content, filename = payroll._export_xlsx()
        self.assertTrue(content.startswith(b'PK'))
        self.assertTrue(filename.endswith('.xlsx'))
        wizard = env['hr.contract.generate.wizard'].create({
            'contract_id': version.id, 'template_id': env.ref('rrhh_velatek_sv.contract_template_sv_permanent').id,
        })
        wizard._render_preview()
        self.assertIn(employee.name, wizard.preview_html)

    def test_attendance_overtime_and_incapacity_across_months(self):
        company = self.env['res.company'].create({
            'name': 'QA incidencias', 'currency_id': self.env.ref('base.USD').id,
        })
        env = self.env(context=dict(self.env.context, allowed_company_ids=[company.id]))
        calendar = company.resource_calendar_id
        calendar.tz = 'America/El_Salvador'
        employee = env['hr.employee'].create({'name': 'Empleado QA incidencias', 'company_id': company.id})
        values = {
            'name': 'CON-INC', 'employee_id': employee.id, CONTRACT_START: '2026-03-01',
            'contract_type_id': env.ref('hr.contract_type_permanent').id,
            'resource_calendar_id': calendar.id, 'wage': 600,
            'velatek_payment_frequency': 'monthly', 'velatek_work_schedule_type': 'full_time',
            'velatek_remuneration_mode': 'fixed', 'state': 'open',
        }
        if ODOO_19:
            contract = employee.version_id
            contract.write(dict(values, date_version='2026-03-01'))
        else:
            contract = env[CONTRACT_MODEL].create(values)

        common = {'employee_id': employee.id, 'contract_id': contract.id, 'company_id': company.id}
        env['hr.attendance'].create({
            'employee_id': employee.id, 'check_in': '2026-03-23 14:00:00',
            'check_out': '2026-03-24 01:00:00',
        })
        incidents = env['hr.employee.incident']
        overtime = incidents.create(dict(common, incident_type='overtime', date='2026-03-23',
                                        quantity_hours=2, overtime_type='daytime'))
        overtime.action_submit()
        overtime.action_approve()
        self.assertAlmostEqual(overtime.amount, 10.0, places=2)
        self.assertIn('2.00 h', overtime.attendance_reconciliation)

        sick = incidents.create(dict(
            common, incident_type='sick_leave', sick_leave_type='maternity',
            date='2026-03-30', date_from='2026-03-30', date_to='2026-04-02', quantity_days=4,
            day_count_mode='calendar', support_file=b'UUE=', sick_settlement_reviewed=True,
            notes='Liquidación revisada para la prueba', sick_ordinary_daily=20, sick_isss_daily=15,
        ))
        sick.action_submit()
        sick.action_approve()

        for start, end, extra in (('2026-03-01', '2026-03-31', 10), ('2026-04-01', '2026-04-30', 0)):
            prep = env['hr.prepayroll'].create({
                'name': f'QA incidencias {start}', 'company_id': company.id,
                'date_start': start, 'date_end': end, 'payment_frequency': 'monthly',
            })
            prep.action_load_employees()
            prep.action_validate()
            prep.action_close()
            payroll = env['hr.payroll'].browse(prep.action_generate_payroll()['res_id'])
            payroll.action_compute()
            payroll.action_validate()
            payroll.action_close()
            line = payroll.line_ids
            self.assertEqual(line.sick_leave_days, 2)
            self.assertEqual(line.sick_ordinary_amount, 40)
            self.assertEqual(line.sick_employer_amount, 0)
            self.assertEqual(line.sick_isss_amount, 30)
            self.assertEqual(line.overtime_amount, extra)
            self.assertAlmostEqual(line.total_earned, 600 - 40 + extra, places=2)
        self.assertEqual(sick.state, 'processed')

    def test_verified_isr_recalculation_reaches_the_payment_and_report(self):
        company = self.env['res.company'].create({
            'name': 'QA conciliación ISR', 'currency_id': self.env.ref('base.USD').id,
        })
        env = self.env(context=dict(self.env.context, allowed_company_ids=[company.id]))
        employee = env['hr.employee'].create({'name': 'Empleado QA ISR', 'company_id': company.id})
        values = {
            'name': 'CON-ISR', 'employee_id': employee.id, CONTRACT_START: '2025-06-01',
            'contract_type_id': env.ref('hr.contract_type_permanent').id,
            'resource_calendar_id': company.resource_calendar_id.id, 'wage': 1000,
            'velatek_payment_frequency': 'monthly', 'velatek_work_schedule_type': 'full_time',
            'velatek_remuneration_mode': 'fixed', 'state': 'open',
        }
        if ODOO_19:
            employee.version_id.write(dict(values, date_version='2025-06-01'))
        else:
            env[CONTRACT_MODEL].create(values)
        prepayroll = env['hr.prepayroll'].create({
            'name': 'QA junio', 'company_id': company.id, 'date_start': '2025-06-01',
            'date_end': '2025-06-30', 'payment_frequency': 'monthly',
        })
        prepayroll.action_load_employees()
        prepayroll.action_validate()
        prepayroll.action_close()
        payroll = env['hr.payroll'].browse(prepayroll.action_generate_payroll()['res_id'])
        payroll.action_compute()
        line = payroll.line_ids
        prior_tax, prior_pay = line.income_tax_amount, line.payment_amount
        line.write({'isr_recalc_reference': 'Papel de trabajo QA', 'isr_recalc_withholding': 0})
        self.assertEqual(line.income_tax_amount, 0)
        self.assertAlmostEqual(line.payment_amount, prior_pay + prior_tax, places=2)
        payroll.action_validate()
        payroll.action_close()
        env['hr.payroll.payment.fiscal.wizard'].create({
            'payroll_id': payroll.id, 'fiscal_date': '2025-06-30', 'register_payment': False,
        }).action_register()
        filing = env['hr.payroll.filing.wizard'].create({
            'company_id': company.id, 'employee_id': employee.id, 'report_type': 'recalc',
            'period': '2025-06-01',
        })
        rows = filing._recalc_rows(date(2025, 1, 1), date(2025, 6, 30))
        self.assertEqual(rows[1][4:8], ['0.00'] * 4)
