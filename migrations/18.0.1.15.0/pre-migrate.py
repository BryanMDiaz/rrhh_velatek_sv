def migrate(cr, version):
    cr.execute("""
        SELECT column_name
          FROM information_schema.columns
         WHERE table_schema = current_schema() AND table_name = 'hr_payroll'
    """)
    columns = {name for (name,) in cr.fetchall()}
    if not {'id', 'company_id', 'date_start', 'date_end', 'payment_frequency', 'payroll_type', 'is_test', 'state'} <= columns:
        return
    cr.execute("""
        SELECT company_id, date_start, date_end, payment_frequency, array_agg(id ORDER BY id)
          FROM hr_payroll
         WHERE payroll_type = 'regular' AND is_test IS NOT TRUE
           AND state IN ('computed', 'validated', 'closed')
         GROUP BY company_id, date_start, date_end, payment_frequency
        HAVING count(*) > 1
         LIMIT 10
    """)
    duplicates = cr.fetchall()
    if duplicates:
        raise ValueError(f'Velatek: concilie las planillas ordinarias duplicadas antes de actualizar: {duplicates}')
