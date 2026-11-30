from odoo import _, release
from odoo.exceptions import UserError


ODOO_19 = release.version_info[0] == 19
CONTRACT_MODEL = 'hr.version' if ODOO_19 else 'hr.contract'
CONTRACT_START = 'contract_date_start' if ODOO_19 else 'date_start'
CONTRACT_END = 'contract_date_end' if ODOO_19 else 'date_end'
EMPLOYEE_CONTRACTS = 'version_ids' if ODOO_19 else 'contract_ids'
EMPLOYEE_SEX = 'sex' if ODOO_19 else 'gender'
EMPLOYEE_BANK_ACCOUNTS = 'bank_account_ids' if ODOO_19 else 'bank_account_id'


def pre_init_hook(env):
    if CONTRACT_MODEL not in env:
        raise UserError(_('Instale primero la aplicación estándar Contratos de empleados (hr_contract) en Odoo 18.'))
