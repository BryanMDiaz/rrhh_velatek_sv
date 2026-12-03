def migrate(cr, version):
    cr.execute("""
        SELECT column_name
          FROM information_schema.columns
         WHERE table_schema = current_schema() AND table_name = 'hr_payroll'
           AND column_name IN ('ledger_move_id', 'ledger_reversal_id')
    """)
    if len(cr.fetchall()) != 2:
        return
    cr.execute("""
        SELECT move_id
          FROM (
                SELECT ledger_move_id AS move_id FROM hr_payroll WHERE ledger_move_id IS NOT NULL
                UNION ALL
                SELECT ledger_reversal_id FROM hr_payroll WHERE ledger_reversal_id IS NOT NULL
          ) AS links
         GROUP BY move_id
        HAVING count(*) > 1
         LIMIT 10
    """)
    duplicates = cr.fetchall()
    if duplicates:
        raise ValueError(f'Velatek: concilie los asientos de nómina vinculados más de una vez: {duplicates}')
