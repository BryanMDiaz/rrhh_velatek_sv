from datetime import timedelta

from psycopg2 import IntegrityError

from odoo import fields
from odoo.exceptions import AccessError, UserError, ValidationError
from odoo.tests import TransactionCase, tagged
from odoo.tests.common import new_test_user


@tagged('post_install', '-at_install', 'velatek_employee_history')
class TestEmployeeHistory(TransactionCase):

    def test_archive_rehire_preserves_contracts_and_history(self):
        today = fields.Date.today()
        employee = self.env['hr.employee'].create({
            'name': 'Persona QA recontratación', 'velatek_dui': '271812650',
        })
        contract = self.env['hr.contract'].create({
            'name': 'Primer contrato', 'employee_id': employee.id, 'date_start': today - timedelta(days=30),
            'state': 'open', 'wage': 900,
        })
        employee.write({'job_title': 'Jefatura de QA'})
        contract.write({'wage': 1000})
        self.env['hr.contract.terms'].create({
            'contract_id': contract.id, 'effective_from': today - timedelta(days=15), 'wage': 1100,
            'calendar_id': employee.company_id.resource_calendar_id.id, 'reason': 'Aumento QA por vigencia',
        })
        departure = today - timedelta(days=10)
        self.env['hr.departure.wizard'].with_context(toggle_active=True).create({
            'employee_id': employee.id, 'departure_date': departure, 'set_date_end': True,
        }).action_register_departure()
        self.assertFalse(employee.active)
        self.assertEqual(contract.state, 'close')
        self.assertEqual(employee.velatek_seniority_days, 21)
        self.assertEqual(employee.velatek_movement_ids.filtered(lambda movement: movement.kind == 'departure').movement_date, departure)
        code = employee.velatek_codigo

        action = employee.action_velatek_rehire()
        new_contract = self.env['hr.contract'].with_context(action['context']).create({
            'name': 'Segundo contrato', 'state': 'open', 'wage': 1200,
        })
        self.assertTrue(employee.active)
        self.assertEqual(new_contract.date_start, today)
        self.assertEqual(employee.velatek_codigo, code)
        self.assertEqual(employee.velatek_seniority_days, 22)
        self.assertEqual(employee.with_context(active_test=False).contract_ids, contract | new_contract)
        self.assertEqual(set(employee.velatek_movement_ids.mapped('kind')), {'job', 'departure', 'rehire'})
        self.assertEqual(employee.velatek_salary_change_ids.previous_wage, 900)
        self.assertEqual(employee.velatek_contract_terms_ids.wage, 1100)

    def test_identification_is_normalized_and_reserved_when_archived(self):
        employees = self.env['hr.employee']
        employee = employees.create({'name': 'Persona QA documento', 'velatek_dui': ' 284357122 '})
        self.assertEqual(employee.velatek_dui, '28435712-2')
        self.assertEqual(employee.velatek_nit, employee.velatek_dui)
        employee.with_context(no_wizard=True).action_archive()
        with self.assertRaises(IntegrityError):
            employees.create({'name': 'Duplicado', 'velatek_dui': '28435712-2'})
        with self.assertRaises(ValidationError):
            employees.create({'name': 'DUI incompleto', 'velatek_dui': '2843571221'})
        with self.assertRaises(ValidationError):
            employees.create({'name': 'Homologación inválida', 'velatek_dui': '138346481', 'velatek_nit': '13834648-2'})

    def test_history_is_private_and_readonly_for_hr(self):
        employee = self.env['hr.employee'].create({'name': 'Persona QA privacidad de expediente'})
        employee.job_title = 'Coordinación de QA'
        movement = employee.velatek_movement_ids
        user = new_test_user(self.env, login='velatek-history-basic', groups='base.group_user')
        hr_user = new_test_user(self.env, login='velatek-history-hr', groups='hr.group_hr_user')
        with self.assertRaises(AccessError):
            movement.with_user(user).read(['kind'])
        self.assertEqual(movement.with_user(hr_user).read(['kind'])[0]['kind'], 'job')
        with self.assertRaises(AccessError):
            movement.with_user(hr_user).write({'details': 'Alteración del historial'})
        with self.assertRaises(UserError):
            employee.action_velatek_rehire()
