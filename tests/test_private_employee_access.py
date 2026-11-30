from odoo.exceptions import AccessError
from odoo.tests import TransactionCase, tagged
from odoo.tests.common import new_test_user


@tagged('post_install', '-at_install', 'velatek_private_access')
class TestPrivateEmployeeAccess(TransactionCase):

    def test_private_fields_and_related_download_permissions(self):
        employee = self.env['hr.employee'].create({
            'name': 'Empleado QA privacidad',
            'velatek_dui': '01234567-8',
            'velatek_bank_account_type': 'savings',
            'velatek_dui_file': b'UUE=',
        })
        attachment = self.env['ir.attachment'].search([
            ('res_model', '=', 'hr.employee'),
            ('res_id', '=', employee.id),
            ('res_field', '=', 'velatek_dui_file'),
        ], limit=1)
        self.assertTrue(attachment)
        incident_model = self.env['hr.employee.incident']
        groups = (
            'base.group_user',
            'hr.group_hr_user',
            'rrhh_velatek_sv.group_hr_responsible',
            'hr.group_hr_manager',
        )
        for index, group in enumerate(groups):
            with self.subTest(group=group):
                user = new_test_user(self.env, login=f'velatek-privacy-{index}', groups=group)
                private_employee = employee.with_user(user)
                private_attachment = attachment.with_user(user)
                fields = ['velatek_dui', 'velatek_bank_account_type']
                medical_fields = incident_model.with_user(user).fields_get(['support_file'])
                if index == 0:
                    self.assertNotIn('support_file', medical_fields)
                    with self.assertRaises(AccessError):
                        private_employee.read(fields)
                    with self.assertRaises(AccessError):
                        private_attachment.read(['datas'])
                else:
                    self.assertIn('support_file', medical_fields)
                    self.assertEqual(private_employee.read(fields)[0]['velatek_dui'], '01234567-8')
                    self.assertEqual(private_attachment.read(['datas'])[0]['datas'], b'UUE=')
