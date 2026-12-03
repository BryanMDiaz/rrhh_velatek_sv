from odoo import models

from .company_scope import check_allowed_company


class IrSequence(models.Model):
    _inherit = 'ir.sequence'

    def init(self):
        super().init()
        self.env.cr.execute("""
            CREATE UNIQUE INDEX IF NOT EXISTS velatek_sequence_company_code_uniq
            ON ir_sequence (company_id, code)
            WHERE company_id IS NOT NULL
              AND code IN ('hr.employee.loan', 'hr.employee.velatek.codigo')
        """)

    def _velatek_next_company_number(self, xmlid, company_id, model, field):
        company_id = company_id or self.env.company.id
        check_allowed_company(self, company_id)
        template = self.env.ref(xmlid).sudo()
        sequences = self.sudo().with_context(active_test=False)
        domain = [('code', '=', template.code), ('company_id', '=', company_id)]
        sequence = sequences.search(domain, limit=1)
        if not sequence:
            # Updating the same company row serializes first use even under
            # REPEATABLE READ, where a row lock alone leaves a stale snapshot.
            self.env.cr.execute('UPDATE res_company SET write_date = write_date WHERE id = %s', (company_id,))
            sequence = sequences.search(domain, limit=1)
            if not sequence:
                sequence = template.copy({
                    'name': template.name, 'company_id': company_id,
                    'number_next': template.number_next_actual,
                })
        records = self.env[model].sudo().with_context(active_test=False)
        number = sequence.next_by_id()
        while records.search_count([('company_id', '=', company_id), (field, '=', number)], limit=1):
            number = sequence.next_by_id()
        return number
