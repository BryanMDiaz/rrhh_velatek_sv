ASSET_ROOT = 'rrhh_velatek_sv/static/src/'
MOVED_ASSETS = {
    'components/prepayroll_lines/prepayroll_lines.js': 'js/prepayroll_lines.js',
    'components/prepayroll_lines/prepayroll_lines.xml': 'xml/prepayroll_lines.xml',
    'components/payroll_spreadsheet/payroll_spreadsheet.js': 'js/payroll_spreadsheet.js',
    'components/payroll_spreadsheet/payroll_spreadsheet.xml': 'xml/payroll_spreadsheet.xml',
    'components/payroll_spreadsheet/payroll_spreadsheet.scss': 'scss/payroll_spreadsheet.scss',
}


def migrate(cr, version):
    """Preserve explicit references in database-defined asset directives."""
    for old_path, new_path in MOVED_ASSETS.items():
        old_path = ASSET_ROOT + old_path
        new_path = ASSET_ROOT + new_path
        cr.execute("""
            UPDATE ir_asset
               SET path = CASE WHEN path = %s THEN %s ELSE path END,
                   target = CASE WHEN target = %s THEN %s ELSE target END
             WHERE path = %s OR target = %s
        """, (old_path, new_path, old_path, new_path, old_path, old_path))
