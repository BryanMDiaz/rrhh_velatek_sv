from datetime import timedelta

from odoo import _, api, fields, models
from odoo.exceptions import ValidationError

from ...compatibility import CONTRACT_END, CONTRACT_MODEL


class HrContractGeneratedDocument(models.Model):
    _name = 'hr.contract.generated.document'
    _inherit = ['mail.activity.mixin', 'rrhh.velatek.company.scope']
    _check_company_auto = True
    _description = 'Documento de Contrato Generado'
    _order = 'generated_date desc, id desc'

    name = fields.Char(string='Nombre', required=True)
    contract_id = fields.Many2one(CONTRACT_MODEL, string='Contrato', required=True, ondelete='cascade', check_company=True, index=True)
    company_id = fields.Many2one(related='contract_id.company_id', store=True, index=True)
    contract_company_id = fields.Many2one(related='contract_id.company_id')
    employee_id = fields.Many2one('hr.employee', string='Empleado', related='contract_id.employee_id', store=True, index=True)
    template_id = fields.Many2one('hr.contract.template', string='Plantilla Utilizada', check_company=True)
    template_version = fields.Integer(
        string='Versión de Plantilla',
        readonly=True,
        copy=False,
    )
    generated_date = fields.Datetime(string='Fecha de Generación', default=fields.Datetime.now)
    generated_by_id = fields.Many2one('res.users', string='Generado por', default=lambda self: self.env.user)
    signature_date = fields.Date(string='Fecha de Firma')
    content_snapshot = fields.Html(string='Contenido Generado (Snapshot)', readonly=True, sanitize=False)
    pdf_attachment_id = fields.Many2one('ir.attachment', string='Archivo PDF', check_company=True)
    
    state = fields.Selection([
        ('draft', 'Borrador'),
        ('generated', 'Generado'),
        ('pending_signature', 'Pendiente de firma'),
        ('signed', 'Firmado'),
        ('cancelled', 'Cancelado')
    ], string='Estado', default='generated')

    signed_attachment_ids = fields.Many2many('ir.attachment', string='Contrato Firmado (Escaneado)', check_company=True)
    notes = fields.Text(string='Notas')

    mtps_document_type = fields.Selection([
        ('original', 'Contrato inicial'),
        ('amendment', 'Modificación'),
        ('extension', 'Prórroga'),
    ], string='Tipo de presentación', default='original', required=True)
    mtps_status = fields.Selection([
        ('not_required', 'No aplica'),
        ('waiting_signature', 'Pendiente de firma'),
        ('pending', 'Pendiente de presentar'),
        ('submitted', 'Presentado, pendiente de acuse'),
        ('observed', 'Observado por el MTPS'),
        ('acknowledged', 'Acuse registrado'),
    ], string='Estado MTPS', compute='_compute_mtps_status', store=True)
    mtps_due_date = fields.Date(string='Fecha de seguimiento', compute='_compute_mtps_status', store=True)
    mtps_submitted_date = fields.Date(string='Fecha de presentación', copy=False)
    mtps_responsible_id = fields.Many2one('res.users', string='Responsable de presentación', copy=False)
    mtps_reference = fields.Char(string='Folio o referencia de presentación', copy=False)
    mtps_ack_date = fields.Date(string='Fecha del acuse', copy=False)
    mtps_ack_file = fields.Binary(string='Acuse del MTPS', attachment=True, copy=False)
    mtps_ack_filename = fields.Char(string='Nombre del archivo de acuse', copy=False)

    mtps_observation_date = fields.Date(string='Fecha de observación', copy=False)
    mtps_observations = fields.Text(string='Observaciones del MTPS', copy=False)
    mtps_correction_date = fields.Date(string='Fecha de subsanación', copy=False)
    mtps_is_overdue = fields.Boolean(string='Presentación vencida', compute='_compute_mtps_overdue')

    @api.depends('mtps_due_date', 'mtps_submitted_date')
    def _compute_mtps_overdue(self):
        today = fields.Date.context_today(self)
        for doc in self:
            doc.mtps_is_overdue = bool(doc.mtps_due_date and
                                       (doc.mtps_submitted_date or today) > doc.mtps_due_date)

    def action_schedule_mtps_followup(self):
        self.ensure_one()
        self.check_access('write')
        if self.mtps_status in ('not_required', 'acknowledged'):
            raise ValidationError(_('El documento no tiene seguimiento pendiente.'))
        responsible = self.mtps_responsible_id
        if not responsible or not responsible.active or not responsible.has_group('hr.group_hr_user'):
            raise ValidationError(_('Seleccione un responsable activo de RRHH para programar el seguimiento.'))
        if self.contract_company_id not in responsible.company_ids:
            raise ValidationError(_('El responsable debe tener acceso a la compañía del contrato.'))
        summary = _('Seguimiento de firma y presentación al MTPS')
        activity_type = self.env.ref('mail.mail_activity_data_todo')
        if not self.activity_ids.filtered(lambda activity: (
            activity.activity_type_id == activity_type and activity.user_id == responsible
            and activity.summary == summary
        )):
            self.activity_schedule(
                'mail.mail_activity_data_todo', user_id=responsible.id, summary=summary,
                date_deadline=self.mtps_due_date if self.mtps_status == 'pending' else fields.Date.context_today(self),
            )

    def _mtps_filing_required(self):
        self.ensure_one()
        professional = self.env.ref('rrhh_velatek_sv.contract_type_professional_services', raise_if_not_found=False)
        return self.contract_id.contract_type_id != professional

    @api.depends(
        'state', 'signature_date', 'contract_id.contract_type_id',
        'mtps_submitted_date', 'mtps_ack_date', 'mtps_ack_file',
        'mtps_observation_date', 'mtps_correction_date',
    )
    def _compute_mtps_status(self):
        for doc in self:
            doc.mtps_due_date = False
            if doc.state == 'cancelled' or not doc._mtps_filing_required():
                doc.mtps_status = 'not_required'
            elif doc.state != 'signed' or not doc.signature_date:
                doc.mtps_status = 'waiting_signature'
            else:
                doc.mtps_due_date = doc.signature_date + timedelta(days=8)
                if doc.mtps_ack_date and doc.mtps_ack_file:
                    doc.mtps_status = 'acknowledged'
                elif doc.mtps_observation_date and not doc.mtps_correction_date:
                    doc.mtps_status = 'observed'
                elif doc.mtps_submitted_date:
                    doc.mtps_status = 'submitted'
                else:
                    doc.mtps_status = 'pending'

    @api.constrains(
        'state', 'signature_date', 'mtps_submitted_date', 'mtps_responsible_id',
        'mtps_reference', 'mtps_ack_date', 'mtps_ack_file', 'contract_id',
        'mtps_observation_date', 'mtps_observations', 'mtps_correction_date', 'signed_attachment_ids',
    )
    def _check_mtps_filing(self):
        for doc in self:
            if doc.state == 'signed' and not doc.signed_attachment_ids:
                raise ValidationError(_('Adjunte el contrato firmado.'))
            if not (doc.mtps_submitted_date or doc.mtps_ack_date or doc.mtps_ack_file
                    or doc.mtps_observation_date or doc.mtps_observations or doc.mtps_correction_date):
                continue
            if not (doc.state == 'signed' and doc.signature_date and doc._mtps_filing_required()):
                raise ValidationError(_('La presentación al MTPS requiere un contrato laboral firmado y su fecha de firma.'))
            if (not doc.mtps_submitted_date or not doc.mtps_responsible_id
                    or not (doc.mtps_reference or '').strip()):
                raise ValidationError(_('Ingrese la fecha, el responsable y la referencia de presentación.'))
            if doc.contract_id.company_id not in doc.mtps_responsible_id.company_ids:
                raise ValidationError(_('El responsable debe tener acceso a la compañía del contrato.'))
            if doc.mtps_submitted_date < doc.signature_date or doc.mtps_submitted_date > fields.Date.context_today(doc):
                raise ValidationError(_('La fecha de presentación debe estar entre la firma y el día de hoy.'))
            today = fields.Date.context_today(doc)
            if doc.mtps_observation_date or doc.mtps_observations or doc.mtps_correction_date:
                if (not doc.mtps_observation_date or not (doc.mtps_observations or '').strip()
                        or not doc.mtps_submitted_date <= doc.mtps_observation_date <= today):
                    raise ValidationError(_('Registre las observaciones y su fecha, entre la presentación y el día de hoy.'))
                if doc.mtps_correction_date and not doc.mtps_observation_date <= doc.mtps_correction_date <= today:
                    raise ValidationError(_('La subsanación debe ocurrir entre la observación y el día de hoy.'))
                if doc.mtps_ack_date and (not doc.mtps_correction_date or doc.mtps_ack_date < doc.mtps_correction_date):
                    raise ValidationError(_('Registre la subsanación antes del acuse.'))
            if doc.mtps_ack_date or doc.mtps_ack_file:
                if not doc.mtps_ack_date or not doc.mtps_ack_file:
                    raise ValidationError(_('Registre la fecha del acuse y suba el archivo correspondiente.'))
                if doc.mtps_ack_date < doc.mtps_submitted_date or doc.mtps_ack_date > fields.Date.context_today(doc):
                    raise ValidationError(_('La fecha del acuse debe estar entre la presentación y el día de hoy.'))

    def _employee_document_contract_metadata(self):
        self.ensure_one()
        end = self.contract_id[CONTRACT_END]
        return {
            'document_number': self.contract_id.name,
            'issue_date': self.signature_date,
            'expiration_date': end if not self.signature_date or not end or end >= self.signature_date else False,
        }

    @api.model
    def _backfill_signed_employee_documents(self):
        documents = self.env['hr.employee.document'].with_context(active_test=False)
        for signed in self.search([('state', '=', 'signed'), ('signed_attachment_ids', '!=', False)]):
            rows = documents.search([
                ('employee_id', '=', signed.employee_id.id),
                ('attachment_id', 'in', signed.signed_attachment_ids.ids),
                ('document_type_id.name', '=', 'Contrato Firmado'),
                ('name', '=', f'Contrato Firmado - {signed.contract_id.name}'),
            ])
            metadata = signed._employee_document_contract_metadata()
            for row in rows:
                values = {field: value for field, value in metadata.items() if value and not row[field]}
                issue = row.issue_date or values.get('issue_date')
                expiry = row.expiration_date or values.get('expiration_date')
                if issue and expiry and expiry < issue:
                    values.pop('issue_date', None)
                    values.pop('expiration_date', None)
                if values:
                    row.write(values)

    @api.model_create_multi
    def create(self, vals_list):
        default_state = self.default_get(['state']).get('state')
        if any(values.get('state', default_state) == 'signed' for values in vals_list):
            raise ValidationError(_('Registre la firma desde el documento generado.'))
        return super().create([dict(values, generated_date=fields.Datetime.now()) for values in vals_list])

    def write(self, vals):
        if vals.get('state') == 'signed' and self.filtered(lambda doc: doc.state != 'signed'):
            raise ValidationError(_('Use Marcar como firmado para registrar la firma.'))
        if {'content_snapshot', 'template_version', 'template_id', 'contract_id', 'generated_date'} & vals.keys():
            raise ValidationError(_('Genere una nueva versión para cambiar el documento contractual.'))
        protected = {'signed_attachment_ids', 'pdf_attachment_id', 'mtps_document_type', 'state'}
        if protected & vals.keys() and self.filtered(lambda doc: doc.state == 'signed'):
            raise ValidationError(_('El documento firmado forma parte del historial del contrato.'))
        if 'signature_date' in vals and self.filtered(lambda doc: doc.state == 'signed' and doc.signature_date):
            raise ValidationError(_('La fecha de una firma registrada se conserva en el historial.'))
        return super().write(vals)

    @api.ondelete(at_uninstall=False)
    def _unlink_except_signed(self):
        if self.filtered(lambda doc: doc.state == 'signed'):
            raise ValidationError(_('Conserve los documentos firmados en el historial del contrato.'))

    def action_mark_signed(self):
        for doc in self:
            if doc.state == 'signed':
                continue
            if doc.state == 'cancelled':
                raise ValidationError(_('El documento está cancelado.'))
            if not doc.signed_attachment_ids:
                raise ValidationError(_('Debe subir el contrato firmado antes de marcarlo como firmado.'))
            if not doc.signature_date or doc.signature_date > fields.Date.context_today(doc):
                raise ValidationError(_('Registre la fecha real de firma antes de marcar el documento como firmado.'))
            doc.check_access('write')
            contract = doc.contract_id
            contract.check_access('read')
            initial = doc.mtps_document_type == 'original' and contract.state == 'draft'
            if initial and contract.velatek_checkpoint not in (False, 'approved'):
                raise ValidationError(_('Apruebe el contrato antes de registrar su firma.'))
            if initial and contract.velatek_approved_at and doc.generated_date < contract.velatek_approved_at:
                raise ValidationError(_('Genere el documento a partir de la versión aprobada del contrato.'))
            super(HrContractGeneratedDocument, doc).write({'state': 'signed'})
            if initial and contract.velatek_checkpoint:
                contract.sudo()._velatek_workflow_write({
                    'velatek_checkpoint': 'signed', 'velatek_signed_document_id': doc.id,
                })
            elif initial:
                contract._velatek_require_contract_manager()
                contract.state = 'open'
            if doc.employee_id:
                # Find the document type for contracts, or just create it without type if not strictly required
                doc_type = self.env['hr.employee.document.type'].search([('name', '=', 'Contrato Firmado')], limit=1)
                if not doc_type:
                    doc_type = self.env['hr.employee.document.type'].create({'name': 'Contrato Firmado'})
                
                for attachment in doc.signed_attachment_ids:
                    self.env['hr.employee.document'].create({
                        'employee_id': doc.employee_id.id,
                        'document_type_id': doc_type.id,
                        'name': f"Contrato Firmado - {doc.contract_id.name}",
                        'attachment_id': attachment.id,
                        **doc._employee_document_contract_metadata(),
                        'verified': True,
                    })
                
    def action_cancel(self):
        for doc in self:
            doc.state = 'cancelled'


class IrAttachment(models.Model):
    _inherit = 'ir.attachment'

    @api.model_create_multi
    def create(self, vals_list):
        docs = self.env['hr.contract.generated.document']
        scoped_values = []
        for vals in vals_list:
            if vals.get('res_model') == docs._name and vals.get('res_id'):
                document = docs.browse(vals['res_id']).exists()
                document.check_access('write')
                if document:
                    vals = dict(vals, company_id=document.company_id.id)
            scoped_values.append(vals)
        return super().create(scoped_values)

    def _check_velatek_signed_attachments(self):
        if self and self.env['hr.contract.generated.document'].sudo().search_count([
            ('state', '=', 'signed'), '|',
            ('signed_attachment_ids', 'in', self.ids), ('pdf_attachment_id', 'in', self.ids),
        ], limit=1):
            raise ValidationError(_('El archivo pertenece a un documento contractual firmado.'))

    def write(self, vals):
        if {'raw', 'datas', 'db_datas', 'res_id', 'res_model', 'public', 'company_id', 'url', 'type'} & vals.keys():
            self.check_access('write')
            self._check_velatek_signed_attachments()
        return super().write(vals)

    @api.ondelete(at_uninstall=False)
    def _unlink_except_velatek_signed(self):
        self._check_velatek_signed_attachments()
