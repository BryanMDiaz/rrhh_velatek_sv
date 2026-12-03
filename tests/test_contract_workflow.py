from datetime import date

from odoo import Command, fields
from odoo.exceptions import AccessError, ValidationError
from odoo.tests import TransactionCase, tagged
from odoo.tests.common import new_test_user


@tagged('post_install', '-at_install', 'velatek_contract_workflow')
class TestContractWorkflow(TransactionCase):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.today = fields.Date.today()
        cls.job = cls.env['hr.job'].create({'name': 'Cargo QA contratos'})
        cls.employee = cls.env['hr.employee'].create({'name': 'Empleado QA contratos', 'job_id': cls.job.id})
        plan = cls.env['account.analytic.plan'].create({'name': 'Plan QA contratos'})
        cls.cost_center = cls.env['account.analytic.account'].create({
            'name': 'Centro QA contratos', 'plan_id': plan.id, 'company_id': cls.env.company.id,
        })
        cls.manager = new_test_user(
            cls.env, login='velatek_contract_manager_qa', groups='hr_contract.group_hr_contract_manager',
        )
        cls.officer = new_test_user(cls.env, login='velatek_contract_officer_qa', groups='hr.group_hr_user')

    def _create_contract(self, **extra):
        return self.env['hr.contract'].with_user(self.manager).create({
            'employee_id': self.employee.id, 'job_id': self.job.id, 'date_start': self.today,
            'contract_type_id': self.env.ref('hr.contract_type_permanent').id,
            'resource_calendar_id': self.env.company.resource_calendar_id.id,
            'velatek_analytic_account_id': self.cost_center.id, 'wage': 900, **extra,
        })

    def test_requires_approval_signature_and_contract_role(self):
        contract = self._create_contract()
        with self.assertRaises(AccessError):
            contract.write({'state': 'open'})
        contract.action_velatek_submit()
        self.assertEqual(contract.velatek_stage, 'review')
        with self.assertRaises(AccessError):
            contract.with_user(self.officer).action_velatek_approve()
        contract.action_velatek_approve()
        with self.assertRaises(ValidationError):
            contract.action_velatek_activate()
        attachment = self.env['ir.attachment'].with_user(self.manager).create({'name': 'QA firmado.pdf', 'raw': b'%PDF-1.4 contrato QA'})
        doc = self.env['hr.contract.generated.document'].with_user(self.manager).create({
            'contract_id': contract.id, 'name': 'Contrato QA firmado', 'signature_date': self.today,
            'signed_attachment_ids': [Command.link(attachment.id)],
        })
        doc.action_mark_signed()
        self.assertEqual(contract.velatek_stage, 'signed')
        self.assertEqual(contract.state, 'draft')
        self.assertEqual(contract.velatek_signed_document_id, doc)
        contract.action_velatek_activate()
        with self.assertRaises(AccessError):
            contract.with_user(self.officer).action_velatek_finish()
        with self.assertRaises(ValidationError):
            contract.write({'wage': 1100})
        contract.action_velatek_finish()
        renewal = contract.action_velatek_renew()
        self.assertEqual(contract.velatek_stage, 'close')
        self.assertEqual(renewal['context']['default_velatek_previous_contract_id'], contract.id)
        self.assertEqual(renewal['context']['default_date_start'], fields.Date.add(self.today, days=1))

    def test_approval_rejects_inclusive_overlap(self):
        end = fields.Date.add(self.today, days=15)
        first = self._create_contract(date_end=end)
        first.action_velatek_submit()
        first.action_velatek_approve()
        second = self._create_contract(date_start=end)
        second.action_velatek_submit()
        with self.assertRaises(ValidationError):
            second.action_velatek_approve()
        second.date_start = fields.Date.add(end, days=1)
        second.action_velatek_approve()
        self.assertEqual(second.velatek_stage, 'approved')

    def test_salary_change_is_prorated_only_from_its_effective_date(self):
        contract = self._create_contract(date_start=date(2026, 1, 1), wage=900)
        self.env['hr.contract.terms'].create({
            'contract_id': contract.id, 'effective_from': date(2026, 2, 6),
            'wage': 1200, 'calendar_id': contract.resource_calendar_id.id, 'reason': 'Aumento QA',
        })
        self.assertEqual(contract._velatek_wage_for_period(date(2026, 1, 16), date(2026, 1, 31), 'biweekly'), (900, 450))
        self.assertEqual(contract._velatek_wage_for_period(date(2026, 2, 1), date(2026, 2, 15), 'biweekly'), (1200, 550))
        self.assertEqual(contract._velatek_wage_for_period(date(2026, 2, 16), date(2026, 2, 28), 'biweekly'), (1200, 600))
