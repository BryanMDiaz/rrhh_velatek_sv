from odoo import _, models, fields
from odoo.exceptions import ValidationError

class HrContractTemplate(models.Model):
    _name = 'hr.contract.template'
    _inherit = ['rrhh.velatek.company.scope']
    _check_company_auto = True

    _velatek_company_dependencies = (
        ('hr.contract', 'velatek_contract_template_id'),
        ('hr.contract.generated.document', 'template_id'),
    )
    _description = 'Plantilla de Contrato'
    _order = 'name'

    name = fields.Char(string='Nombre', required=True)
    contract_type_id = fields.Many2one('hr.contract.type', string='Tipo de contrato')
    version = fields.Integer(string='Versión', default=1)
    active = fields.Boolean(string='Activo', default=True)
    description = fields.Text(string='Descripción')
    body_html = fields.Html(string='Contenido', sanitize=False)
    company_id = fields.Many2one('res.company', string='Compañía', default=lambda self: self.env.company, index=True)
    is_default = fields.Boolean(string='Por defecto para el tipo de contrato')
    notes = fields.Text(string='Notas internas')

    _sql_constraints = [
        (
            'name_company_uniq',
            'unique(name, company_id, version)',
            'El nombre y la versión de la plantilla deben ser únicos por compañía.',
        )
    ]

    def write(self, vals):
        versioned = {'name', 'version', 'body_html', 'contract_type_id', 'company_id'}
        if versioned & vals.keys() and self and self.env['hr.contract.generated.document'].sudo().search_count(
            [('template_id', 'in', self.ids)], limit=1,
        ):
            raise ValidationError(_('La plantilla ya se usó para emitir documentos. Cree una versión nueva.'))
        return super().write(vals)

    def action_new_version(self):
        self.ensure_one()
        self.check_access('write')
        family = self.with_context(active_test=False).search([
            ('name', '=', self.name), ('company_id', '=', self.company_id.id),
        ], order='version desc, id desc')
        first = family.sorted('id')[:1]
        self.env.cr.execute('UPDATE hr_contract_template SET write_date = write_date WHERE id = %s', (first.id,))
        version = self.copy({
            'version': family[0].version + 1, 'active': True, 'is_default': False,
        })
        return {
            'type': 'ir.actions.act_window', 'res_model': self._name, 'res_id': version.id,
            'view_mode': 'form', 'target': 'current',
        }

    def action_preview_template(self):
        self.ensure_one()
        return {
            'name': 'Vista previa de la plantilla',
            'type': 'ir.actions.act_window',
            'res_model': 'hr.contract.generate.wizard',
            'views': [(self.env.ref('rrhh_velatek_sv.hr_contract_generate_wizard_view_form').id, 'form')],
            'target': 'new',
            'context': {
                'contract_preview_only': True,
                'default_template_id': self.id,
                'preview_company_id': (self.company_id or self.env.company).id,
            },
        }
