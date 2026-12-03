from odoo.tools import SQLmodule_access_pinmodule_access_pin


LEGACY_RULES = (
    'hr_prepayroll_rule_company',
    'hr_prepayroll_line_rule_company',
    'hr_employee_production_rule_company',
    'hr_employee_incident_rule_company',
    'hr_contract_template_rule_company',
)

# Reject inconsistent historical links without reassigning financial records.
COMPANY_LINKS = (
    ('hr_contract', 'employee_id', 'hr_employee'),
    ('hr_employee_loan', 'employee_id', 'hr_employee'),
    ('hr_employee_loan', 'contract_id', 'hr_contract'),
    ('hr_employee_loan', 'advance_prepayroll_id', 'hr_prepayroll'),
    ('hr_employee_loan', 'advance_settled_payroll_id', 'hr_payroll'),
    ('hr_payroll', 'prepayroll_id', 'hr_prepayroll'),
    ('hr_payroll_line', 'employee_id', 'hr_employee'),
    ('hr_payroll_line', 'contract_id', 'hr_contract'),
    ('hr_prepayroll_line', 'employee_id', 'hr_employee'),
    ('hr_prepayroll_line', 'contract_id', 'hr_contract'),
    ('hr_employee_incident', 'employee_id', 'hr_employee'),
    ('hr_employee_incident', 'contract_id', 'hr_contract'),
    ('hr_employee_production', 'employee_id', 'hr_employee'),
    ('hr_employee_production', 'contract_id', 'hr_contract'),
)


def migrate(cr, version):
    tables = {name for table, _, target in COMPANY_LINKS for name in (table, target)}
    tables.add('hr_employee_beneficiary')
    cr.execute("""
        SELECT table_name, column_name
          FROM information_schema.columns
         WHERE table_schema = current_schema()
           AND table_name IN %s
    """, (tuple(sorted(tables)),))
    columns = set(cr.fetchall())
    if ('hr_employee_beneficiary', 'employee_id') in columns:
        cr.execute('SELECT id FROM hr_employee_beneficiary WHERE employee_id IS NULL ORDER BY id LIMIT 10')
        orphans = [row[0] for row in cr.fetchall()]
        if orphans:
            raise ValueError(f'Velatek: asigne un empleado a los beneficiarios {orphans} antes de actualizar.')
    for table, field, target in COMPANY_LINKS:
        if {(table, field), (table, 'company_id'), (target, 'company_id')} <= columns:
            cr.execute(SQL("""
                SELECT operation.id
                  FROM %s operation
                  JOIN %s linked ON linked.id = operation.%s
                 WHERE operation.company_id IS DISTINCT FROM linked.company_id
                 ORDER BY operation.id LIMIT 10
            """, SQL.identifier(table), SQL.identifier(target), SQL.identifier(field)))
            conflicts = [row[0] for row in cr.fetchall()]
            if conflicts:
                raise ValueError(f'Velatek: concilie las compañías de {table}.{field} en los registros {conflicts} antes de actualizar.')

    cr.execute("""
        UPDATE ir_model_data
           SET noupdate = False
         WHERE module = 'rrhh_velatek_sv' AND name IN %s
    """, (LEGACY_RULES,))
