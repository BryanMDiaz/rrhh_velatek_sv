REQUIRED_CONSTRAINTS = (
    'hr_employee_velatek_codigo_unique',
    'hr_employee_loan_company_name_unique',
    'hr_employee_loan_active_advance_no_overlap',
    'hr_employee_loan_installment_loan_sequence_unique',
    'hr_prepayroll_official_period_no_overlap',
)


def migrate(cr, version):
    # Odoo can defer and log unsuccessful constraint creations during updates.
    # Fail this migration if any consistency guarantee is still missing.
    cr.execute("""
        SELECT conname
          FROM pg_constraint
         WHERE connamespace = current_schema()::regnamespace AND conname IN %s
    """, (REQUIRED_CONSTRAINTS,))
    missing = set(REQUIRED_CONSTRAINTS) - {name for (name,) in cr.fetchall()}
    if missing:
        raise ValueError(
            'Velatek: no se pudieron aplicar las restricciones: '
            + ', '.join(sorted(missing))
            + '. Revise los datos históricos y el registro de PostgreSQL.'
        )
