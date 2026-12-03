def migrate(cr, version):
    cr.execute("""
        UPDATE account_move AS move
           SET velatek_payroll_id = links.payroll_id,
               velatek_payroll_move_kind = links.move_kind
          FROM (
                SELECT id AS payroll_id, ledger_move_id AS move_id, 'original' AS move_kind
                  FROM hr_payroll WHERE ledger_move_id IS NOT NULL
                UNION ALL
                SELECT id, ledger_reversal_id, 'reversal'
                  FROM hr_payroll WHERE ledger_reversal_id IS NOT NULL
          ) AS links
         WHERE move.id = links.move_id
    """)
