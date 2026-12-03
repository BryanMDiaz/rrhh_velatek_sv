from odoo.tools import SQL


IDENTIFIER_FIELDS = ('velatek_dui', 'velatek_nit', 'velatek_nup', 'velatek_isss')


def migrate(cr, version):
    cr.execute("""
        SELECT column_name FROM information_schema.columns
         WHERE table_schema = current_schema() AND table_name = 'hr_employee'
    """)
    existing = {name for (name,) in cr.fetchall()}
    for name in IDENTIFIER_FIELDS:
        if name not in existing:
            continue
        column = SQL.identifier(name)
        value = SQL('NULLIF(btrim(%s), %s)', column, '')
        if name == 'velatek_dui':
            value = SQL(
                "regexp_replace(%s, %s, %s)", value,
                r'^([0-9]{8})([0-9])$', r'\1-\2',
            )
        elif name == 'velatek_nit':
            value = SQL(
                'regexp_replace(regexp_replace(%s, %s, %s), %s, %s)', value,
                r'^([0-9]{8})([0-9])$', r'\1-\2',
                r'^([0-9]{4})([0-9]{6})([0-9]{3})([0-9])$', r'\1-\2-\3-\4',
            )
        cr.execute(SQL("""
            WITH normalized AS (
                SELECT id, company_id, %s AS identifier FROM hr_employee
            )
            SELECT company_id, array_agg(id ORDER BY id)
              FROM normalized WHERE identifier IS NOT NULL
             GROUP BY company_id, identifier HAVING count(*) > 1 LIMIT 10
        """, value))
        duplicates = cr.fetchall()
        if duplicates:
            raise ValueError(
                f'Velatek: concilie los duplicados de {name} por compañía antes de actualizar. '
                f'Compañías e IDs de empleados: {duplicates}'
            )
        cr.execute(SQL(
            'UPDATE hr_employee SET %s = %s WHERE %s IS DISTINCT FROM %s',
            column, value, column, value,
        ))
