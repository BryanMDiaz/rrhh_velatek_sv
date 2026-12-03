def migrate(cr, version):
    cr.execute("""
        UPDATE ir_model_data
           SET noupdate = TRUE
         WHERE module = 'rrhh_velatek_sv'
           AND model IN (
               'hr.sv.labor.rate', 'hr.sv.minimum.wage', 'hr.sv.pension.parameter',
               'hr.sv.social.security.parameter', 'hr.sv.isr.table', 'hr.sv.isr.bracket'
           )
    """)
