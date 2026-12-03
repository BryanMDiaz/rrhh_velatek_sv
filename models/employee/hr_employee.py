import re

from odoo import _, api, fields, models
from odoo.exceptions import ValidationError
from odoo.tools import SQL

from ..company_scope import check_allowed_company, check_company_transfer

EMPLOYEE_COMPANY_DEPENDENCIES = (
    ('hr.contract', 'employee_id'),
    ('hr.employee.document', 'employee_id'),
    ('hr.employee.beneficiary', 'employee_id'),
    ('hr.employee.velatek.movement', 'employee_id'),
)

LEGACY_FILE_FIELDS = (
    'velatek_cv_file',
    'velatek_dui_file',
    'velatek_isss_afp_file',
    'velatek_contract_file',
    'velatek_warning_letter_file',
    'velatek_resignation_file',
)

IDENTIFIERS = {
    'velatek_dui': 'El DUI ya está registrado para otro empleado de esta compañía.',
    'velatek_nit': 'El NIT ya está registrado para otro empleado de esta compañía.',
    'velatek_nup': 'El NUP ya está registrado para otro empleado de esta compañía.',
    'velatek_isss': 'El ISSS ya está registrado para otro empleado de esta compañía.',
}


def normalize_identity(values):
    values = dict(values)
    for field in (*IDENTIFIERS, 'passport_id'):
        if field in values:
            value = values[field]
            if value is False or value is None:
                value = ''
            values[field] = str(value).strip() or False
    dui = values.get('velatek_dui')
    nit = values.get('velatek_nit')
    if dui and re.fullmatch(r'[0-9]{9}', dui):
        values['velatek_dui'] = f'{dui[:8]}-{dui[8:]}'
    if nit and re.fullmatch(r'[0-9]{14}', nit):
        values['velatek_nit'] = f'{nit[:4]}-{nit[4:10]}-{nit[10:13]}-{nit[13:]}'
    if nit and re.fullmatch(r'[0-9]{9}', nit):
        values['velatek_nit'] = f'{nit[:8]}-{nit[8:]}'
    if values.get('passport_id'):
        values['passport_id'] = values['passport_id'].upper()
    return values


VELATEK_CERTIFICATES = [
    ('basico', 'Nivel básico'),
    ('bachiller', 'Bachiller'),
    ('tecnico', 'Técnico'),
    ('profesorado', 'Profesorado'),
    ('egresado', 'Egresado'),
    ('ingenieria', 'Ingeniería'),
    ('arquitectura', 'Arquitectura / Arquitecto'),
    ('medicina', 'Medicina / Médico'),
    ('en_curso', 'Estudios en curso'),
]


class HrEmployee(models.Model):
    _inherit = 'hr.employee'
    _check_company_auto = True

    company_id = fields.Many2one(index=True)

    # DATOS PERSONALES
    velatek_codigo = fields.Char(string='Codigo', copy=False)
    
    _sql_constraints = [
        ('velatek_codigo_unique', 'unique(company_id, velatek_codigo)', 'El código debe ser único por compañía.'),
        *((f'{field}_uniq_company', '', message) for field, message in IDENTIFIERS.items()),
    ]

    def init(self):
        super().init()
        for field in IDENTIFIERS:
            identifier = SQL.identifier(field)
            self.env.cr.execute(SQL("""
                CREATE UNIQUE INDEX IF NOT EXISTS %s
                ON hr_employee (company_id, %s)
                WHERE %s IS NOT NULL AND %s <> ''
            """, SQL.identifier(f'hr_employee_{field}_uniq_company'), identifier, identifier, identifier))
    
    certificate = fields.Selection(
        selection_add=VELATEK_CERTIFICATES,
        ondelete={key: 'set null' for key, _label in VELATEK_CERTIFICATES},
    )

    velatek_nombre_pila = fields.Char(string='Nombre')
    velatek_primer_apellido = fields.Char(string='Primer Apellido')
    velatek_segundo_apellido = fields.Char(string='Segundo Apellido')
    velatek_apellido_casada = fields.Char(string='Apellido de casada')
    
    velatek_short_name = fields.Char(compute="_compute_velatek_short_name", string="Nombre Corto")

    @api.depends('velatek_nombre_pila', 'velatek_primer_apellido')
    def _compute_velatek_short_name(self):
        for rec in self:
            first_name = rec.velatek_nombre_pila.split(' ')[0] if rec.velatek_nombre_pila else ''
            first_surname = rec.velatek_primer_apellido.strip() if rec.velatek_primer_apellido else ''
            rec.velatek_short_name = f"{first_name} {first_surname}".strip()
    velatek_profesion = fields.Char(string='Profesion/Officio')
    velatek_nombre_afp = fields.Char(groups='hr.group_hr_user', string='Nombre de la AFP (Legacy)', help='Campo deprecado. Usar el catálogo velatek_afp_id en su lugar.')
    velatek_cuenta_bancaria = fields.Char(groups='hr.group_hr_user', string='Cuenta Bancaria (Legacy)', help='Campo deprecado. Usar el campo estándar bank_account_id (res.partner.bank) en su lugar.')

    # DATOS DE IDENTIFICACIÓN
    velatek_dui = fields.Char(groups='hr.group_hr_user', string='DUI')
    sv_spu_document_type = fields.Selection(
        [('01', 'DUI'), ('02', 'Pasaporte')], string='Documento para Planilla Única',
        default='01', groups='hr.group_hr_user',
    )
    velatek_is_homologated = fields.Boolean(groups='hr.group_hr_user', string='Homologado con NIT', default=True)
    velatek_lugar_expedicion_dui = fields.Char(groups='hr.group_hr_user', string='Lugar de expedición del DUI')
    velatek_fecha_expedicion_dui = fields.Date(groups='hr.group_hr_user', string='Fecha de expedición del DUI')
    velatek_fecha_vencimiento_dui = fields.Date(groups='hr.group_hr_user', string='Fecha de vencimiento del DUI')
    velatek_nit = fields.Char(groups='hr.group_hr_user', string='NIT')
    velatek_nup = fields.Char(groups='hr.group_hr_user', string='NUP')
    velatek_isss = fields.Char(groups='hr.group_hr_user', string='ISSS')

    # INFORMACIÓN PREVISIONAL
    velatek_afp_id = fields.Many2one('hr.afp', string='AFP', groups='hr.group_hr_user')
    velatek_previsional_state = fields.Selection([
        ('normal', 'Cotizante normal'),
        ('pensioner', 'Pensionado'),
        ('not_applicable', 'No aplica'),
        ('other', 'Otro')
    ], groups='hr.group_hr_user', string='Estado previsional')

    # INFORMACIÓN BANCARIA
    velatek_payment_method = fields.Selection([
        ('transfer', 'Transferencia bancaria'),
        ('check', 'Cheque'),
        ('cash', 'Efectivo')
    ], groups='hr.group_hr_user', string='Forma de pago')
    velatek_bank_id = fields.Many2one('res.bank', groups='hr.group_hr_user', string='Nombre del Banco')
    velatek_bank_account_type = fields.Selection([
        ('savings', 'Ahorro'),
        ('checking', 'Corriente'),
        ('other', 'Otro')
    ], groups='hr.group_hr_user', string='Tipo de cuenta bancaria')

    # INFORMACIÓN ADMINISTRATIVA
    velatek_company_entry_date = fields.Date(string='Fecha de ingreso a la empresa')
    velatek_employment_type = fields.Selection([
        ('permanent', 'Permanente'),
        ('temporary', 'Temporal'),
        ('eventual', 'Eventual'),
        ('intern', 'Pasante'),
        ('professional_services', 'Servicios Profesionales'),
        ('other', 'Otro')
    ], string='Tipo de empleado')
    velatek_analytic_account_id = fields.Many2one('account.analytic.account', string='Centro de costo', check_company=True)
    velatek_employee_file_status = fields.Selection([
        ('incomplete', 'Incompleto'),
        ('pending_documents', 'Pendiente de documentos'),
        ('complete', 'Completo'),
        ('validated', 'Validado')
    ], string='Estado del expediente', compute='_compute_employee_file_status', groups='hr.group_hr_user')
    velatek_file_validated = fields.Boolean(copy=False, readonly=True, groups='hr.group_hr_user')
    velatek_file_missing = fields.Char(
        string='Documentos pendientes', compute='_compute_employee_file_status', groups='hr.group_hr_user',
    )

    # CONTACTO DE EMERGENCIA
    velatek_emergency_relation = fields.Selection([
        ('father', 'Padre'),
        ('mother', 'Madre'),
        ('spouse', 'Cónyuge'),
        ('sibling', 'Hermano/a'),
        ('child', 'Hijo/a'),
        ('other', 'Otro')
    ], groups='hr.group_hr_user', string='Parentesco de emergencia')

    # BENEFICIARIOS
    velatek_beneficiary_ids = fields.One2many(
        'hr.employee.beneficiary', 'employee_id', string='Beneficiarios', groups='hr.group_hr_user',
    )

    # DOCUMENTACIÓN LEGAL
    velatek_document_ids = fields.One2many(
        'hr.employee.document', 'employee_id', string='Documentos', groups='hr.group_hr_user',
    )
    # Binary fields kept for compatibility
    velatek_cv_file = fields.Binary(groups='hr.group_hr_user', string='Currículum Vitae (Archivo)', attachment=True)
    velatek_cv_filename = fields.Char(string='Nombre del archivo CV')
    
    velatek_dui_file = fields.Binary(groups='hr.group_hr_user', string='Copia de DUI (Archivo)', attachment=True)
    velatek_dui_filename = fields.Char(string='Nombre del archivo DUI')
    
    velatek_isss_afp_file = fields.Binary(groups='hr.group_hr_user', string='Copia de AFP/ISSS (Archivo)', attachment=True)
    velatek_isss_afp_filename = fields.Char(string='Nombre del archivo AFP/ISSS')
    
    velatek_contract_file = fields.Binary(groups='hr.group_hr_user', string='Contrato Firmado (Archivo)', attachment=True)
    velatek_contract_filename = fields.Char(string='Nombre del archivo Contrato')
    
    velatek_resignation_file = fields.Binary(groups='hr.group_hr_user', string='Carta de Renuncia/Despido (Archivo)', attachment=True)
    velatek_resignation_filename = fields.Char(string='Nombre del archivo Renuncia/Despido')
    
    velatek_warning_letter_file = fields.Binary(groups='hr.group_hr_user', string='Cartas de Amonestación (Archivo)', attachment=True)
    velatek_warning_letter_filename = fields.Char(string='Nombre del archivo Amonestación')

    @api.onchange('velatek_dui', 'velatek_nit', 'velatek_is_homologated')
    def _onchange_velatek_identity(self):
        formatted = normalize_identity({'velatek_dui': self.velatek_dui, 'velatek_nit': self.velatek_nit})
        self.velatek_dui = formatted['velatek_dui']
        self.velatek_nit = self.velatek_dui if self.velatek_is_homologated and self.velatek_dui else formatted['velatek_nit']

    @api.constrains('velatek_dui', 'velatek_nit', 'velatek_is_homologated')
    def _check_velatek_identity(self):
        for employee in self:
            dui, nit = employee.velatek_dui, employee.velatek_nit
            if dui and not re.fullmatch(r'[0-9]{8}-[0-9]', dui):
                raise ValidationError(_('El DUI debe tener el formato 00000000-0.'))
            if nit:
                pattern = r'[0-9]{8}-[0-9]' if employee.velatek_is_homologated else r'[0-9]{4}-[0-9]{6}-[0-9]{3}-[0-9]'
                if not re.fullmatch(pattern, nit):
                    raise ValidationError(_('Revise el formato del NIT según el tipo de documento seleccionado.'))
                if employee.velatek_is_homologated and dui and nit != dui:
                    raise ValidationError(_('El NIT homologado debe coincidir con el DUI.'))

    @api.constrains('sv_spu_document_type', 'passport_id')
    def _check_velatek_passport(self):
        for employee in self:
            if employee.sv_spu_document_type == '02' and employee.passport_id and not re.fullmatch(r'[A-Z0-9]{1,20}', employee.passport_id):
                raise ValidationError(_('El pasaporte para Planilla Única debe contener entre 1 y 20 letras o números.'))

    @api.constrains('velatek_fecha_expedicion_dui', 'velatek_fecha_vencimiento_dui')
    def _check_velatek_dui_dates(self):
        for employee in self:
            issue = employee.velatek_fecha_expedicion_dui
            expiry = employee.velatek_fecha_vencimiento_dui
            if issue and expiry and expiry < issue:
                raise ValidationError(_('El vencimiento del DUI no puede ser anterior a su expedición.'))

    @api.constrains('birthday')
    def _check_birthday(self):
        today = fields.Date.context_today(self)
        for record in self:
            if record.birthday and record.birthday > today:
                raise ValidationError("La fecha de nacimiento no puede ser futura.")

    @api.onchange('velatek_nombre_pila', 'velatek_primer_apellido', 'velatek_segundo_apellido', 'velatek_apellido_casada')
    def _onchange_name_parts(self):
        """Sincroniza los campos personalizados de nombre con el campo estándar 'name' de Odoo."""
        for record in self:
            parts = []
            if record.velatek_nombre_pila:
                parts.append(record.velatek_nombre_pila.strip())
            if record.velatek_primer_apellido:
                parts.append(record.velatek_primer_apellido.strip())
            if record.velatek_segundo_apellido:
                parts.append(record.velatek_segundo_apellido.strip())
            if record.velatek_apellido_casada:
                parts.append(f"de {record.velatek_apellido_casada.strip()}")
            
            if parts:
                record.name = " ".join(parts)

    @api.onchange('name')
    def _onchange_full_name(self):
        """Intenta separar el nombre completo en partes cuando el usuario escribe en el campo principal."""
        for record in self:
            if not record.name:
                continue
            
            # Evitar ciclo infinito: comprobar si el nombre coincide con las partes actuales
            parts = []
            if record.velatek_nombre_pila: parts.append(record.velatek_nombre_pila.strip())
            if record.velatek_primer_apellido: parts.append(record.velatek_primer_apellido.strip())
            if record.velatek_segundo_apellido: parts.append(record.velatek_segundo_apellido.strip())
            if record.velatek_apellido_casada: parts.append(f"de {record.velatek_apellido_casada.strip()}")
            current_computed = " ".join(parts)
            
            if record.name.strip() == current_computed:
                continue

            name = record.name.strip()
            de_match = re.search(r'\s+de\s+', name, flags=re.IGNORECASE)
            
            if de_match:
                before_de = name[:de_match.start()].strip()
                after_de = name[de_match.end():].strip()
                
                before_parts = before_de.split()
                if len(before_parts) > 1:
                    record.velatek_primer_apellido = before_parts[-1]
                    record.velatek_nombre_pila = " ".join(before_parts[:-1])
                else:
                    record.velatek_primer_apellido = before_de
                    record.velatek_nombre_pila = ""
                    
                record.velatek_segundo_apellido = False
                record.velatek_apellido_casada = after_de
            else:
                record.velatek_apellido_casada = False
                words = name.split()
                if len(words) == 1:
                    record.velatek_nombre_pila = words[0]
                    record.velatek_primer_apellido = False
                    record.velatek_segundo_apellido = False
                elif len(words) == 2:
                    record.velatek_nombre_pila = words[0]
                    record.velatek_primer_apellido = words[1]
                    record.velatek_segundo_apellido = False
                elif len(words) == 3:
                    record.velatek_nombre_pila = words[0]
                    record.velatek_primer_apellido = words[1]
                    record.velatek_segundo_apellido = words[2]
                else:
                    # 4 o más palabras: los últimos dos son apellidos, el resto es nombre
                    record.velatek_segundo_apellido = words[-1]
                    record.velatek_primer_apellido = words[-2]
                    record.velatek_nombre_pila = " ".join(words[:-2])

    @api.model_create_multi
    def create(self, vals_list):
        vals_list = [normalize_identity(dict(vals, velatek_file_validated=False)) for vals in vals_list]
        identity_defaults = self.default_get(['velatek_is_homologated']) if any(vals.get('velatek_dui') for vals in vals_list) else {}
        for vals in vals_list:
            if vals.get('velatek_is_homologated', identity_defaults.get('velatek_is_homologated')) and vals.get('velatek_dui'):
                vals.setdefault('velatek_nit', vals['velatek_dui'])
        defaults = self.default_get(['company_id', 'velatek_codigo'])
        for vals in vals_list:
            company_id = vals.get('company_id', defaults.get('company_id')) or self.env.company.id
            check_allowed_company(self, company_id)
            vals.setdefault('company_id', company_id)
            if 'velatek_codigo' not in vals and not defaults.get('velatek_codigo'):
                vals['velatek_codigo'] = self.env['ir.sequence']._velatek_next_company_number(
                    'rrhh_velatek_sv.seq_hr_employee_velatek_codigo', company_id, self._name, 'velatek_codigo',
                )
        employees = super().create(vals_list)
        for emp in employees:
            if emp.name and emp.work_contact_id and emp.work_contact_id.name != emp.name:
                emp.work_contact_id.name = emp.name
        return employees

    def write(self, vals):
        if 'company_id' in vals:
            check_company_transfer(self, vals['company_id'], EMPLOYEE_COMPANY_DEPENDENCIES)
        elif vals.get('resource_id'):
            resource = self.env['resource.resource'].browse(vals['resource_id'])
            resource.check_access('read')
            check_company_transfer(self, resource.company_id.id, EMPLOYEE_COMPANY_DEPENDENCIES)
        if {'velatek_employee_file_status', 'velatek_file_validated'} & vals.keys():
            raise ValidationError('El estado se actualiza con los archivos. Usa «Validar expediente» para aprobarlo.')
        vals = normalize_identity(vals)
        if vals.get('velatek_dui') and 'velatek_nit' not in vals and vals.get('velatek_is_homologated', True):
            homologated = self if 'velatek_is_homologated' in vals else self.filtered('velatek_is_homologated')
            if homologated and homologated != self:
                super(HrEmployee, homologated).write(dict(vals, velatek_nit=vals['velatek_dui']))
                res = super(HrEmployee, self - homologated).write(vals)
            else:
                if homologated:
                    vals['velatek_nit'] = vals['velatek_dui']
                res = super().write(vals)
        else:
            res = super().write(vals)
        if vals.keys() & {*LEGACY_FILE_FIELDS, 'velatek_employment_type', 'velatek_company_entry_date', 'sv_spu_document_type'}:
            self._sync_employee_file_status()
        if 'name' in vals or any(f in vals for f in ['velatek_nombre_pila', 'velatek_primer_apellido', 'velatek_segundo_apellido', 'velatek_apellido_casada']):
            for emp in self:
                if emp.name and emp.work_contact_id and emp.work_contact_id.name != emp.name:
                    emp.work_contact_id.name = emp.name
        return res

    def _sync_employee_file_status(self):
        validated = self.filtered('velatek_file_validated')
        if validated:
            super(HrEmployee, validated).write({'velatek_file_validated': False})

    @api.depends(
        *LEGACY_FILE_FIELDS, 'velatek_employment_type', 'velatek_company_entry_date',
        'sv_spu_document_type', 'velatek_file_validated', 'velatek_document_ids.active',
        'velatek_document_ids.document_type_id', 'velatek_document_ids.document_number',
        'velatek_document_ids.document_type_id.active', 'velatek_document_ids.document_type_id.code',
        'velatek_document_ids.document_type_id.name', 'velatek_document_ids.document_type_id.requires_number',
        'velatek_document_ids.document_type_id.requires_issue_date',
        'velatek_document_ids.document_type_id.requires_expiration_date',
        'velatek_document_ids.issue_date', 'velatek_document_ids.expiration_date',
        'velatek_document_ids.attachment_file', 'velatek_document_ids.attachment_id.file_size',
    )
    def _compute_employee_file_status(self):
        today = fields.Date.context_today(self)
        required_types = self.env['hr.employee.document.type'].search([
            ('is_required_for_employee_file', '=', True),
        ])
        for employee in self:
            documents = employee.velatek_document_ids.filtered(lambda doc: doc.active and doc.document_type_id.active)
            uploaded = {field for field in LEGACY_FILE_FIELDS if employee[field]}
            supplied = documents.filtered(lambda doc: doc.attachment_file or doc.attachment_id.file_size)
            valid = supplied.filtered(lambda doc: (
                (not doc.issue_date or doc.issue_date <= today)
                and (not doc.expiration_date or doc.expiration_date >= today)
                and (not doc.document_type_id.requires_number or doc.document_number)
                and (not doc.document_type_id.requires_issue_date or doc.issue_date)
                and (not doc.document_type_id.requires_expiration_date or doc.expiration_date)
            ))
            def document_keys(records):
                return {
                    value.strip().casefold()
                    for doc_type in records.document_type_id
                    for value in (doc_type.code, doc_type.name) if value
                }

            valid_keys = document_keys(valid)
            managed_keys = document_keys(documents)
            passport = employee.sv_spu_document_type == '02'
            requirements = [
                (self.env._('Identificación'), {'pasaporte'} if passport else {'dui', 'copia de dui'},
                 'velatek_dui_file' if not passport else None),
            ]
            employment = employee.velatek_employment_type
            if employee.velatek_company_entry_date or employment:
                requirements.append((self.env._('Contrato firmado'), {'contrato firmado', 'contrato_firmado'},
                                     'velatek_contract_file'))
            if employment in ('permanent', 'temporary', 'eventual'):
                requirements.append((self.env._('Afiliación AFP/ISSS'), {'afp/isss', 'copia de afp/isss', 'afp_isss'},
                                     'velatek_isss_afp_file'))
            missing = [
                label for label, keys, legacy_field in requirements
                if not (keys & valid_keys or (legacy_field in uploaded and not keys & managed_keys))
            ]
            missing.extend((required_types - valid.document_type_id).mapped('name'))
            employee.velatek_file_missing = ', '.join(dict.fromkeys(missing))
            if missing:
                employee.velatek_employee_file_status = 'pending_documents' if uploaded or supplied else 'incomplete'
            else:
                employee.velatek_employee_file_status = 'validated' if employee.velatek_file_validated else 'complete'

    def action_validate_employee_file(self):
        from ..operational_security import USER, require_group

        self.ensure_one()
        require_group(self, USER)
        if self.velatek_employee_file_status != 'complete':
            raise ValidationError(self.env._('Complete los documentos pendientes del expediente: %s.',
                                            self.velatek_file_missing or '—'))
        return super().write({'velatek_file_validated': True})


class ResourceResource(models.Model):
    _inherit = 'resource.resource'

    def write(self, vals):
        if 'company_id' in vals:
            employees = self.env['hr.employee'].sudo().with_context(active_test=False).search([
                ('resource_id', 'in', self.ids),
            ])
            if employees:
                check_company_transfer(
                    employees.with_env(self.env), vals['company_id'], EMPLOYEE_COMPANY_DEPENDENCIES,
                )
        return super().write(vals)
