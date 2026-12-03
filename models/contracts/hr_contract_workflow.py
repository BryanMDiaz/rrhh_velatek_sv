from odoo import _, api, fields, models
from odoo.exceptions import AccessError, ValidationError

from ...compatibility import CONTRACT_MODEL


CONTRACT_MANAGER = 'hr_contract.group_hr_contract_manager'
WORKFLOW_TOKEN = object()
STAGES = [
    ('draft', 'Borrador'), ('review', 'En revisión'), ('approved', 'Aprobado'),
    ('signed', 'Firmado'), ('open', 'Vigente'), ('close', 'Finalizado'),
    ('cancel', 'Cancelado'),
]


class HrContractWorkflow(models.Model):
    _inherit = CONTRACT_MODEL

    # Existing contracts have no checkpoint and retain their native lifecycle.
    velatek_checkpoint = fields.Selection(STAGES[:4], copy=False, readonly=True, tracking=True)
    velatek_approved_at = fields.Datetime(copy=False, readonly=True)
    velatek_stage = fields.Selection(STAGES, compute='_compute_velatek_stage')
    velatek_previous_contract_id = fields.Many2one(
        CONTRACT_MODEL, string='Contrato anterior', copy=False, index=True,
        check_company=True, ondelete='restrict',
    )
    velatek_signed_document_id = fields.Many2one(
        'hr.contract.generated.document', string='Contrato firmado', copy=False,
        readonly=True, check_company=True, ondelete='restrict',
    )
    velatek_benefit_notes = fields.Text(string='Prestaciones pactadas')
    velatek_benefit_ids = fields.One2many('hr.sv.benefit', 'contract_id', groups='hr.group_hr_manager')

    @api.depends('state', 'velatek_checkpoint')
    def _compute_velatek_stage(self):
        for contract in self:
            contract.velatek_stage = contract.state if contract.state != 'draft' else contract.velatek_checkpoint or 'draft'

    @api.model_create_multi
    def create(self, vals_list):
        defaults = self.default_get(['state', 'kanban_state'])
        managed_values = []
        for vals in vals_list:
            state = vals.get('state', defaults.get('state', 'draft'))
            incoming = vals.get('kanban_state', defaults.get('kanban_state')) == 'done'
            if not self.env.su and (state != 'draft' or incoming):
                raise AccessError(_('Cree el contrato en borrador y siga el flujo de aprobación.'))
            managed_values.append(dict(
                vals, velatek_checkpoint='draft' if state == 'draft' and not incoming else False,
                velatek_signed_document_id=False, velatek_approved_at=False,
            ))
        return super().create(managed_values)

    def _velatek_require_contract_manager(self):
        if not self.env.su and not self.env.user.has_group(CONTRACT_MANAGER):
            raise AccessError(_('Esta operación requiere permisos de responsable de contratos.'))

    def _velatek_workflow_write(self, vals):
        return self.with_context(velatek_contract_workflow=WORKFLOW_TOKEN).write(vals)

    def write(self, vals):
        internal = self.env.context.get('velatek_contract_workflow') is WORKFLOW_TOKEN
        managed = self.filtered('velatek_checkpoint')
        if not internal:
            if {'velatek_checkpoint', 'velatek_signed_document_id', 'velatek_approved_at'} & vals.keys():
                raise AccessError(_('Use las acciones del contrato para registrar la aprobación o la firma.'))
            if 'state' in vals and self.filtered(lambda contract: contract.state != vals['state']):
                self._velatek_require_contract_manager()
                if managed.filtered(lambda contract: contract.state != vals['state']) and not self.env.su:
                    raise AccessError(_('Use las acciones del contrato para cambiar su estado.'))
            if vals.get('kanban_state') == 'done' and managed.filtered(lambda contract: contract.state == 'draft'):
                raise ValidationError(_('El contrato solo queda vigente después de aprobarse y firmarse.'))
            locked = managed.filtered(lambda contract: contract.velatek_checkpoint in ('approved', 'signed'))
            protected = {
                'employee_id', 'company_id', 'job_id', 'date_start', 'date_end', 'wage', 'resource_calendar_id',
                'contract_type_id', 'velatek_work_schedule_type', 'velatek_payment_frequency',
                'velatek_analytic_account_id', 'velatek_analytic_distribution', 'velatek_benefit_notes', 'velatek_previous_contract_id',
                'velatek_remuneration_mode', 'velatek_production_unit', 'velatek_production_rate',
                'velatek_work_location_id', 'velatek_rotating_shift', 'velatek_minimum_wage_sector',
                'sv_honorarium_isr_profile', 'sv_honorarium_isr_rate', 'sv_honorarium_isr_reference',
            } & vals.keys()
            for contract in locked:
                for field in protected:
                    current = contract[field]
                    field_type = contract._fields[field].type
                    desired = vals[field]
                    if field_type == 'many2one':
                        current, desired = current.id, desired or False
                    elif field_type == 'date':
                        desired = fields.Date.to_date(desired) or False
                    if current != desired:
                        raise ValidationError(_('Registre el cambio mediante una vigencia salarial o una renovación.'))
        if 'date_end' in vals:
            end = fields.Date.to_date(vals['date_end']) or False
            changing = self.filtered(lambda c: c.state in ('open', 'close') and end != c.date_end)
            changing._velatek_lock_payroll_inputs()
            for contract in changing:
                if end and contract.velatek_terms_ids.filtered(lambda term: term.effective_from > end):
                    raise ValidationError(_('Revise las vigencias salariales posteriores al fin del contrato.'))
                if end or contract.date_end:
                    first_affected = fields.Date.add(min(day for day in (end, contract.date_end) if day), days=1)
                    covered_until = max(end, contract.date_end) if end and contract.date_end else False
                    contract._velatek_check_payroll_history(first_affected, covered_until)
        return super().write(vals)

    @api.constrains('employee_id', 'company_id', 'date_start', 'date_end', 'state', 'velatek_checkpoint', 'velatek_previous_contract_id')
    def _check_velatek_contract_period(self):
        reserved = self.filtered(lambda c: c.employee_id and (c.state in ('open', 'close')
                                 or c.state == 'draft' and c.velatek_checkpoint in ('approved', 'signed')))
        if reserved:
            # Reservations and native activations for an employee must serialize.
            self.env.cr.execute(
                'UPDATE hr_employee SET write_date = write_date WHERE id IN %s',
                (tuple(reserved.employee_id.ids),),
            )
        for contract in reserved:
            domain = [
                ('id', '!=', contract.id), ('employee_id', '=', contract.employee_id.id),
                ('company_id', '=', contract.company_id.id),
                '|', ('state', 'in', ('open', 'close')),
                '&', ('state', '=', 'draft'), ('velatek_checkpoint', 'in', ('approved', 'signed')),
                '|', ('date_end', '=', False), ('date_end', '>=', contract.date_start),
            ]
            if contract.date_end:
                domain.append(('date_start', '<=', contract.date_end))
            if not contract.velatek_checkpoint:
                domain.append(('velatek_checkpoint', '!=', False))
            if self.sudo().with_context(active_test=False).search_count(domain, limit=1):
                raise ValidationError(_('El empleado ya tiene un contrato incompatible en las fechas indicadas.'))

        for contract in self.filtered('velatek_previous_contract_id'):
            prior = contract.velatek_previous_contract_id
            if (prior.employee_id != contract.employee_id or prior.company_id != contract.company_id
                    or not prior.date_end or contract.date_start <= prior.date_end):
                raise ValidationError(_('La renovación debe comenzar después del fin del contrato anterior del mismo empleado.'))

    def _velatek_check_approval_data(self):
        for contract in self:
            if not all(contract[field] for field in (
                'employee_id', 'company_id', 'job_id', 'contract_type_id', 'resource_calendar_id',
                'velatek_work_schedule_type', 'velatek_payment_frequency', 'velatek_analytic_account_id', 'date_start',
            )):
                raise ValidationError(_('Complete empleado, empresa, cargo, tipo, horario, jornada, frecuencia, centro de costo e inicio.'))
            fixed_types = [self.env.ref(f'hr.contract_type_{name}', raise_if_not_found=False) for name in ('temporary', 'seasonal')]
            if any(contract.contract_type_id == contract_type for contract_type in fixed_types) and not contract.date_end:
                raise ValidationError(_('Indique el fin del contrato temporal o de temporada.'))
            contract._check_contract_activation_requirements(approval=True)

    def action_velatek_submit(self):
        self.check_access('write')
        if self.filtered(lambda c: c.state != 'draft' or c.velatek_checkpoint not in (False, 'draft')):
            raise ValidationError(_('Solo puede enviar a revisión un contrato en borrador.'))
        self._velatek_workflow_write({'velatek_checkpoint': 'review'})

    def action_velatek_approve(self):
        self._velatek_require_contract_manager()
        self.check_access('write')
        if self.filtered(lambda c: c.state != 'draft' or c.velatek_checkpoint != 'review'):
            raise ValidationError(_('Solo puede aprobar contratos en revisión.'))
        self._velatek_check_approval_data()
        self._velatek_workflow_write({'velatek_checkpoint': 'approved', 'velatek_approved_at': fields.Datetime.now()})

    def action_velatek_return_draft(self):
        self._velatek_require_contract_manager()
        self.check_access('write')
        if self.filtered(lambda c: c.state != 'draft' or c.velatek_checkpoint not in ('review', 'approved')):
            raise ValidationError(_('Solo puede devolver a borrador contratos en revisión o aprobados sin firma.'))
        self._velatek_workflow_write({'velatek_checkpoint': 'draft', 'velatek_approved_at': False})

    def action_velatek_activate(self):
        self._velatek_require_contract_manager()
        self.check_access('write')
        today = fields.Date.context_today(self)
        for contract in self:
            document = contract.velatek_signed_document_id
            if (contract.state != 'draft' or contract.velatek_checkpoint != 'signed'
                    or document.state != 'signed' or not document.signed_attachment_ids):
                raise ValidationError(_('Registre el documento firmado antes de activar el contrato.'))
            if contract.date_start > today or (contract.date_end and contract.date_end < today):
                raise ValidationError(_('La fecha actual debe estar dentro de la vigencia del contrato.'))
        self._velatek_workflow_write({'state': 'open'})

    def action_velatek_finish(self):
        self._velatek_require_contract_manager()
        self.check_access('write')
        today = fields.Date.context_today(self)
        for contract in self:
            if contract.state != 'open' or contract.date_start > today:
                raise ValidationError(_('Solo puede finalizar un contrato vigente.'))
            end = min(contract.date_end or today, today)
            contract._velatek_workflow_write({'date_end': end, 'state': 'close'})

    def action_velatek_renew(self):
        self.ensure_one()
        self._velatek_require_contract_manager()
        self.check_access('read')
        if self.state not in ('open', 'close') or not self.date_end:
            raise ValidationError(_('Para renovar, el contrato anterior debe tener una fecha de finalización.'))
        return {
            'type': 'ir.actions.act_window', 'name': _('Renovar contrato'), 'res_model': self._name,
            'views': [(False, 'form')], 'target': 'current',
            'context': {
                **{f'default_{name}': self[name].id for name in (
                    'company_id', 'employee_id', 'job_id', 'contract_type_id', 'velatek_analytic_account_id',
                    'resource_calendar_id', 'velatek_work_location_id',
                )},
                'default_velatek_previous_contract_id': self.id,
                'default_velatek_analytic_distribution': self.velatek_analytic_distribution,
                'default_date_start': fields.Date.add(self.date_end, days=1),
                'default_wage': self._velatek_terms_on(self.date_end)[0],
                'default_velatek_payment_frequency': self.velatek_payment_frequency,
                'default_velatek_work_schedule_type': self.velatek_work_schedule_type,
                'default_velatek_remuneration_mode': self.velatek_remuneration_mode,
                'default_velatek_production_unit': self.velatek_production_unit,
                'default_velatek_production_rate': self.velatek_production_rate,
                'default_velatek_benefit_notes': self.velatek_benefit_notes,
            },
        }

    def _safe_write_for_cron(self, vals, from_cron=False):
        contracts = self
        if vals.get('state') == 'close':
            today = fields.Date.context_today(self)
            contracts = self.filtered(lambda c: not c.velatek_checkpoint or not c.date_end
                                      or c.date_end < today or (c.employee_id.work_permit_expiration_date
                                                               and c.employee_id.work_permit_expiration_date <= today))
        contracts = contracts.with_context(velatek_contract_workflow=WORKFLOW_TOKEN)
        return super(HrContractWorkflow, contracts)._safe_write_for_cron(vals, from_cron)

    @api.model
    def update_state(self):
        self._velatek_require_contract_manager()
        context = dict(self.env.context)
        if not self.env.su:
            context.pop('from_cron', None)
        return super(HrContractWorkflow, self.with_context(context)).update_state()
