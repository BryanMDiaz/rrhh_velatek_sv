from odoo import Command
from odoo.exceptions import AccessError, UserError
from odoo.tests import TransactionCase, tagged
from odoo.tests.common import new_test_user


@tagged('post_install', '-at_install', 'velatek_multi_company')
class TestMultiCompanyScope(TransactionCase):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.company_a = cls.env.company
        cls.company_b = cls.env['res.company'].create({'name': 'Velatek QA B'})
        cls.manager_a = new_test_user(
            cls.env, login='velatek_qa_manager_a', groups='hr.group_hr_manager',
            company_id=cls.company_a.id, company_ids=[Command.set(cls.company_a.ids)],
        )
        cls.manager_both = new_test_user(
            cls.env, login='velatek_qa_manager_both', groups='hr.group_hr_manager',
            company_id=cls.company_a.id, company_ids=[Command.set((cls.company_a | cls.company_b).ids)],
        )

        cls.employee_a = cls._make_employee(cls.company_a)
        cls.employee_b = cls._make_employee(cls.company_b, user=cls.manager_both)
        cls.contract_b = cls.env['hr.contract'].with_company(cls.company_b).create({
            'name': 'Contrato QA B', 'employee_id': cls.employee_b.id,
            'date_start': '2026-01-01', 'wage': 1000,
        })

    @classmethod
    def _make_employee(cls, company, user=None):
        return cls.env['hr.employee'].with_company(company).create({
            'name': f'Empleado QA {company.name}',
            'company_id': company.id,
            'user_id': user.id if user else False,
        })

    def _payroll_values(self, company):
        return {
            'name': 'Planilla QA', 'company_id': company.id,
            'date_start': '2026-02-01', 'date_end': '2026-02-28', 'is_test': True,
        }

    def test_session_blocks_create_read_and_transfer(self):
        payrolls = self.env['hr.payroll']
        payroll_b = payrolls.create(self._payroll_values(self.company_b))
        only_a = payrolls.with_user(self.manager_a).with_context(allowed_company_ids=self.company_a.ids)
        payroll_a = only_a.create(self._payroll_values(self.company_a))
        self.assertFalse(only_a.search([('id', '=', payroll_b.id)]))
        with self.assertRaises(AccessError):
            only_a.browse(payroll_b.id).check_access('read')
        with self.assertRaises(AccessError):
            only_a.browse(payroll_b.id)._export_xlsx()
        with self.assertRaises(AccessError):
            only_a.create(self._payroll_values(self.company_b))
        with self.assertRaises(AccessError):
            payroll_a.write({'company_id': self.company_b.id})
        with self.assertRaises(AccessError):
            only_a.with_user(self.manager_both).create(self._payroll_values(self.company_b))
        enabled = only_a.with_user(self.manager_both).with_context(
            allowed_company_ids=(self.company_b | self.company_a).ids,
        )
        self.assertEqual(enabled.browse(payroll_b.id).name, payroll_b.name)

    def test_self_service_does_not_override_company_rule(self):
        beneficiary = self.env['hr.employee.beneficiary'].create({
            'employee_id': self.employee_b.id, 'name': 'Beneficiario', 'relationship': 'Familiar',
        })
        self.assertEqual(beneficiary.company_id, self.company_b)
        with self.assertRaises(AccessError):
            beneficiary.with_user(self.manager_both).with_context(
                allowed_company_ids=self.company_a.ids,
            ).check_access('read')

    def test_related_company_cannot_be_overridden(self):
        beneficiaries = self.env['hr.employee.beneficiary'].with_user(self.manager_a).with_context(
            allowed_company_ids=self.company_a.ids, default_company_id=self.company_a.id,
        )
        with self.assertRaises(AccessError):
            beneficiaries.create({
                'employee_id': self.employee_b.id, 'name': 'Beneficiario', 'relationship': 'Familiar',
                'company_id': self.company_a.id,
            })

    def test_payroll_and_loan_require_consistent_links(self):
        payroll = self.env['hr.payroll'].create(self._payroll_values(self.company_a))
        with self.assertRaises(UserError):
            self.env['hr.payroll.line'].create({
                'payroll_id': payroll.id, 'employee_id': self.employee_b.id,
                'contract_id': self.contract_b.id,
            })
        with self.assertRaises(UserError):
            self.env['hr.employee.loan'].create({
                'employee_id': self.employee_b.id, 'contract_id': self.contract_b.id,
                'principal_amount': 100, 'company_id': self.company_a.id, 'first_payment_date': '2026-02-15',
                'loan_type_id': self.env.ref('rrhh_velatek_sv.loan_type_personal').id,
            })

    def test_employee_sequence_is_independent_per_company(self):
        sequence = self.env['ir.sequence']
        code = 'hr.employee.velatek.codigo'
        a = sequence.search([('code', '=', code), ('company_id', '=', self.company_a.id)])
        b = sequence.search([('code', '=', code), ('company_id', '=', self.company_b.id)])
        self.assertEqual(len(a), 1)
        self.assertEqual(len(b), 1)
        prior_b = b.number_next_actual
        employee = self._make_employee(self.company_a)
        b.invalidate_recordset(['number_next_actual'])
        self.assertNotEqual(employee.velatek_codigo, self.employee_a.velatek_codigo)
        self.assertEqual(b.number_next_actual, prior_b)
