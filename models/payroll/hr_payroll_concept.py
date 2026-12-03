from math import isfinite

from odoo import _, api, fields, models
from odoo.exceptions import AccessError, ValidationError

from ..operational_security import MANAGER, RESPONSIBLE, USER, require_group


PAYROLL_TYPES = [
    ('regular', 'Ordinaria'), ('professional_services', 'Servicios profesionales'),
    ('complementary', 'Complementaria'), ('adjustment', 'Ajuste'), ('retroactive', 'Retroactiva'),
    ('settlement', 'Liquidación'), ('bonus', 'Aguinaldo'), ('q25', 'Quincena 25'),
    ('vacation', 'Vacación'), ('extraordinary', 'Extraordinaria'), ('other', 'Otra'),
]


class HrPayrollConcept(models.Model):
    _inherit = 'hr.incident.concept'

    payroll_kind = fields.Selection(
        [('earning', 'Ingreso'), ('deduction', 'Deducción'), ('contribution', 'Aportación patronal')],
        string='Tipo en nómina',
    )
    payroll_description = fields.Text(string='Descripción para nómina')
    payroll_sequence = fields.Integer(string='Secuencia de cálculo', default=10)
    payroll_method = fields.Selection([
        ('fixed', 'Importe fijo'), ('percentage', 'Porcentaje del salario ordinario del período'),
        ('quantity', 'Cantidad por tarifa'), ('rule', 'Regla de salario diario por cantidad'),
    ], default='fixed', required=True, string='Método de cálculo')
    payroll_value = fields.Float(string='Importe, porcentaje o tarifa', default=0)
    payroll_account_id = fields.Many2one('account.account', string='Cuenta contable', check_company=True)
    payroll_date_from = fields.Date(string='Vigente desde')
    payroll_date_to = fields.Date(string='Vigente hasta')
    payroll_requires_approval = fields.Boolean(string='Requiere aprobación', default=True)

    _sql_constraints = [
        ('payroll_code_scope_uniq', '', 'El código de concepto ya existe en esta compañía.'),
    ]

    def init(self):
        super().init()
        self.env.cr.execute("""
            CREATE UNIQUE INDEX IF NOT EXISTS hr_incident_concept_payroll_code_scope_uniq
                ON hr_incident_concept (COALESCE(company_id, 0), lower(btrim(code)))
             WHERE payroll_kind IS NOT NULL
        """)

    @api.constrains('payroll_kind', 'code', 'payroll_date_from', 'payroll_date_to', 'payroll_value')
    def _check_payroll_definition(self):
        for concept in self.filtered('payroll_kind'):
            if not (concept.code or '').strip():
                raise ValidationError(_('Indique el código del concepto de nómina.'))
            if concept.payroll_date_from and concept.payroll_date_to and concept.payroll_date_from > concept.payroll_date_to:
                raise ValidationError(_('La fecha final del concepto debe ser posterior al inicio.'))
            if not isfinite(concept.payroll_value) or concept.payroll_value < 0:
                raise ValidationError(_('El valor del concepto debe ser finito y no negativo.'))

    def _velatek_lock_concept_companies(self, company_ids):
        # Also serialize global definitions, which can affect multiple companies.
        if company_ids:
            self.env.cr.execute('SELECT id FROM res_company WHERE id IN %s ORDER BY id FOR UPDATE', (tuple(company_ids),))
            self.env.cr.execute('UPDATE res_company SET write_date = write_date WHERE id IN %s', (tuple(company_ids),))

    def write(self, vals):
        if any(key.startswith('payroll_') or key in {
            'code', 'name', 'active', 'company_id', 'is_recurring', 'affects_isss', 'affects_afp', 'affects_isr',
        } for key in vals) and (vals.get('payroll_kind') or self.filtered('payroll_kind')):
            require_group(self, MANAGER)
            companies = self.company_id.ids if all(concept.company_id for concept in self) else self.env['res.company'].sudo().search([]).ids
            if vals.get('company_id'):
                companies += [vals['company_id']]
            self._velatek_lock_concept_companies(set(companies))
        return super().write(vals)

    @api.model_create_multi
    def create(self, vals_list):
        if any(vals.get('payroll_kind') for vals in vals_list) or self.env.context.get('default_payroll_kind'):
            require_group(self, MANAGER)
        return super().create(vals_list)

    def _velatek_snapshot(self, assignment, line):
        self.ensure_one()
        salary = 0.0 if line.remuneration_mode == 'production' else line.period_wage
        factor = self.payroll_value
        quantity = assignment.quantity
        method = self.payroll_method
        base = 0
        if method == 'percentage':
            base = salary
            raw = base * factor / 100
        elif method == 'quantity':
            raw = quantity * factor
        elif method == 'rule':
            base = line.base_wage / 30
            raw = base * quantity * factor
        else:
            raw = factor
        if not isfinite(raw):
            raise ValidationError(_('El importe del concepto %s excede el rango permitido.', self.display_name))
        currency = line.currency_id or assignment.company_id.currency_id
        earning = self.payroll_kind == 'earning'
        return {
            'assignment': assignment.id, 'concept': self.id, 'code': self.code,
            'name': self.name, 'reference': assignment.reference, 'category': self.incident_category,
            'approved_by': assignment.approved_by_id.id, 'kind': self.payroll_kind, 'sequence': self.payroll_sequence,
            'method': method, 'base': base, 'value': factor, 'quantity': quantity,
            'amount': currency.round(raw), 'recurring': self.is_recurring,
            'account': self.payroll_account_id.id or False,
            'isss': earning and self.affects_isss,
            'afp': earning and self.affects_afp,
            'isr': earning and self.affects_isr,
        }


class HrPayrollConceptAssignment(models.Model):
    _name = 'hr.payroll.concept.assignment'
    _description = 'Aplicación de concepto de nómina'
    _inherit = ['rrhh.velatek.company.scope']
    _check_company_auto = True
    _order = 'date_from desc, id desc'

    company_id = fields.Many2one('res.company', required=True, default=lambda self: self.env.company, index=True)
    contract_id = fields.Many2one('hr.contract', string='Contrato', required=True, check_company=True, index=True, ondelete='restrict')
    employee_id = fields.Many2one(related='contract_id.employee_id', store=True, index=True)
    concept_id = fields.Many2one('hr.incident.concept', string='Concepto', required=True, check_company=True, index=True, ondelete='restrict')
    payroll_type = fields.Selection(PAYROLL_TYPES, required=True, default='regular', string='Tipo de planilla', index=True)
    date_from = fields.Date(string='Desde', required=True, default=fields.Date.context_today, index=True)
    date_to = fields.Date(string='Hasta')
    quantity = fields.Float(string='Cantidad', required=True, default=1)
    reference = fields.Char(string='Referencia de autorización', required=True)
    state = fields.Selection([('draft', 'Borrador'), ('approved', 'Autorizada'), ('cancelled', 'Cancelada')],
                             string='Estado', required=True, default='draft', index=True, copy=False)
    approved_by_id = fields.Many2one('res.users', string='Autorizado por', readonly=True, copy=False)

    _sql_constraints = [
        ('concept_period_uniq', 'unique(contract_id, concept_id, payroll_type, date_from, reference)',
         'Ya existe esta aplicación del concepto.'),
    ]

    @api.constrains('concept_id', 'date_from', 'date_to', 'quantity', 'reference')
    def _check_input(self):
        for assignment in self:
            if not assignment.concept_id.payroll_kind:
                raise ValidationError(_('Configure primero el concepto para su uso en nómina.'))
            if assignment.date_to and assignment.date_to < assignment.date_from:
                raise ValidationError(_('La fecha final debe ser posterior al inicio.'))
            if not isfinite(assignment.quantity) or assignment.quantity <= 0 or not (assignment.reference or '').strip():
                raise ValidationError(_('Indique una cantidad positiva y la referencia de autorización.'))

    @api.model_create_multi
    def create(self, vals_list):
        if any(vals.get('state', 'draft') != 'draft' or vals.get('approved_by_id') for vals in vals_list):
            raise AccessError(_('Registre el concepto en borrador y use Autorizar.'))
        protected = [dict(vals, state='draft', approved_by_id=False) for vals in vals_list]
        return super().create(protected)

    def write(self, vals):
        if {'state', 'approved_by_id'} & vals.keys() or self.filtered(lambda row: row.state != 'draft'):
            raise ValidationError(_('Use las acciones de autorización. Una aplicación autorizada se conserva para auditoría.'))
        return super().write(vals)

    @api.ondelete(at_uninstall=False)
    def _unlink_except_draft(self):
        if self.filtered(lambda row: row.state != 'draft'):
            raise ValidationError(_('Conserve las aplicaciones que ya pasaron por autorización.'))

    def action_approve(self):
        self.check_access('write')
        for row in self:
            require_group(row, RESPONSIBLE if row.concept_id.payroll_requires_approval else USER)
        if self.filtered(lambda row: row.state != 'draft' or not row.concept_id.active or not row.concept_id.payroll_kind):
            raise ValidationError(_('Solo se autorizan aplicaciones en borrador de conceptos vigentes.'))
        self.env['hr.incident.concept']._velatek_lock_concept_companies(self.company_id.ids)
        return super().write({'state': 'approved', 'approved_by_id': self.env.uid})

    def action_cancel(self):
        self.check_access('write')
        require_group(self, RESPONSIBLE)
        self.env['hr.incident.concept']._velatek_lock_concept_companies(self.company_id.ids)
        return super().write({'state': 'cancelled'})


class HrPayrollConceptReservation(models.Model):
    _name = 'hr.payroll.concept.reservation'
    _description = 'Aplicación registrada de un concepto de nómina'
    _check_company_auto = True

    payroll_line_id = fields.Many2one('hr.payroll.line', required=True, index=True, ondelete='cascade', check_company=True)
    company_id = fields.Many2one(related='payroll_line_id.company_id', store=True, index=True)
    assignment_id = fields.Many2one('hr.payroll.concept.assignment', required=True, index=True, ondelete='restrict', check_company=True)
    active = fields.Boolean(default=True)
    exclusive = fields.Boolean(required=True)

    _sql_constraints = [
        ('exclusive_assignment_uniq', '', 'El concepto de aplicación única ya se autorizó en otra planilla.'),
    ]

    def init(self):
        super().init()
        self.env.cr.execute("""
            CREATE UNIQUE INDEX IF NOT EXISTS hr_payroll_concept_reservation_exclusive_assignment_uniq
                ON hr_payroll_concept_reservation (assignment_id)
             WHERE active AND exclusive
        """)
