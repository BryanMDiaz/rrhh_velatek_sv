from datetime import timedelta

from odoo import _, api, fields, models
from odoo.exceptions import AccessError, ValidationError

from ..operational_security import MANAGER, require_group


class HrSvLegalVersion(models.AbstractModel):
    _name = 'hr.sv.legal.version'
    _inherit = ['mail.thread']
    _description = 'Control de versiones de parámetros legales'

    legal_responsible_id = fields.Many2one(
        'res.users', string='Responsable', default=lambda self: self.env.user, tracking=True,
    )
    legal_authorized_by_id = fields.Many2one('res.users', string='Autorizado por', readonly=True, copy=False, tracking=True)
    legal_authorized_at = fields.Datetime(string='Fecha de autorización', readonly=True, copy=False, tracking=True)
    legal_authorization = fields.Char(string='Referencia de autorización', copy=False, tracking=True)
    legal_status = fields.Selection([
        ('draft', 'Borrador'), ('approved', 'Autorizado'), ('legacy', 'Vigencia anterior'),
    ], compute='_compute_legal_status', string='Estado')

    @api.depends('active', 'legal_authorized_by_id')
    def _compute_legal_status(self):
        for row in self:
            row.legal_status = 'legacy' if row.active else 'draft'
            if row.legal_authorized_by_id:
                row.legal_status = 'approved'

    @api.model_create_multi
    def create(self, vals_list):
        require_group(self, MANAGER)
        if not self.env.su:
            vals_list = [dict(vals, active=False, legal_authorized_by_id=False, legal_authorized_at=False)
                         for vals in vals_list]
        return super().create(vals_list)

    def write(self, vals):
        require_group(self, MANAGER)
        if not self.env.su:
            self.check_access('write')
            self._lock_legal_catalog()
            self.invalidate_recordset()
            if {'active', 'legal_authorized_by_id', 'legal_authorized_at'} & vals.keys() or self.filtered('active'):
                raise AccessError(_('Los parámetros vigentes se conservan. Use Nueva versión o Autorizar.'))
        return super().write(vals)

    @api.ondelete(at_uninstall=False)
    def _unlink_unless_draft(self):
        require_group(self, MANAGER)
        if not self.env.su:
            self._lock_legal_catalog()
            self.invalidate_recordset()
            if self.filtered(lambda row: row.active or row.legal_authorized_by_id):
                raise ValidationError(_('Conserve las versiones autorizadas y las vigencias anteriores.'))

    def _legal_scope_fields(self):
        return ()

    def _legal_scope_domain(self):
        self.ensure_one()
        return [(key, '=', self[key].id if self._fields[key].type == 'many2one' else self[key])
                for key in self._legal_scope_fields()]

    def _lock_legal_catalog(self):
        self.env.cr.execute('UPDATE ir_model SET write_date = write_date WHERE model = %s', (self._name,))

    def _check_legal_history(self, end=None):
        self.ensure_one()
        domain = [
            ('is_test', '=', False), ('state', 'in', ('validated', 'closed')),
            ('date_end', '>=', self.date_from),
            ('date_start', '<=', end or self.date_to or '9999-12-31'),
        ]
        if 'company_id' in self._fields and self.company_id:
            domain.append(('company_id', '=', self.company_id.id))
        if self.env['hr.payroll'].sudo().search_count(domain, limit=1):
            raise ValidationError(_('La nueva vigencia coincide con planillas oficiales ya aprobadas o cerradas.'))

    def _check_legal_payload(self):
        self.ensure_one()
        if not ((self.legal_reference or '').strip() and (self.legal_authorization or '').strip()
                and self.legal_responsible_id):
            raise ValidationError(_('Indique normativa, respaldo de autorización y responsable.'))

    def _legal_predecessor(self):
        self.ensure_one()
        return self.sudo().search(self._legal_scope_domain() + [
            ('active', '=', True), ('date_from', '<', self.date_from),
            '|', ('date_to', '=', False), ('date_to', '>=', self.date_from),
        ])

    def action_authorize_legal(self):
        self.ensure_one()
        require_group(self, MANAGER)
        self.check_access('write')
        self._lock_legal_catalog()
        self.invalidate_recordset()
        if self.active or self.legal_authorized_by_id:
            raise ValidationError(_('Autorice una versión en borrador.'))
        self._check_legal_payload()
        self._check_legal_history()
        previous = self._legal_predecessor()
        if len(previous) > 1:
            raise ValidationError(_('Concilie las vigencias anteriores antes de autorizar.'))
        if previous:
            self._check_legal_history(end=previous.date_to or '9999-12-31')
            previous.write({'date_to': self.date_from - timedelta(days=1)})
            previous.message_post(body=_('Vigencia finalizada por la autorización de %s.', self.display_name))
        self.sudo().write({
            'active': True, 'legal_authorized_by_id': self.env.uid, 'legal_authorized_at': fields.Datetime.now(),
        })
        self.message_post(body=_('Versión autorizada. Respaldo %s.', self.legal_authorization))

    def action_new_legal_version(self):
        self.ensure_one()
        require_group(self, MANAGER)
        self.check_access('read')
        row = self.copy(default={
            'active': False, 'date_from': max(fields.Date.context_today(self), self.date_from + timedelta(days=1)),
            'date_to': False,
        })
        row.message_post(body=_('Borrador creado a partir de %s (ID %s).', self.display_name, self.id))
        return {'type': 'ir.actions.act_window', 'res_model': self._name,
                'res_id': row.id, 'view_mode': 'form', 'target': 'current'}
