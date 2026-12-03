from datetime import timedelta

from dateutil.relativedelta import relativedelta

from odoo import _, api, fields, models
from odoo.exceptions import UserError

from ...compatibility import CONTRACT_END, CONTRACT_MODEL, CONTRACT_START


HR_GROUP = 'hr.group_hr_user'
JOB_FIELDS = ('job_id', 'job_title', 'department_id', 'work_location_id', 'parent_id')


class HrEmployeeMovement(models.Model):
    _name = 'hr.employee.velatek.movement'
    _description = 'Historial de movimientos del empleado'
    _order = 'movement_date desc, id desc'
    _check_company_auto = True

    employee_id = fields.Many2one('hr.employee', required=True, index=True, ondelete='restrict', check_company=True)
    company_id = fields.Many2one(related='employee_id.company_id', store=True, index=True)
    movement_date = fields.Date(string='Fecha', required=True, index=True)
    kind = fields.Selection([
        ('job', 'Cambio de cargo'),
        ('transfer', 'Traslado'),
        ('manager', 'Cambio de jefe'),
        ('departure', 'Salida'),
        ('rehire', 'Reactivación'),
        ('salary', 'Cambio de salario base'),
    ], string='Movimiento', required=True)
    details = fields.Text(string='Cambios')
    departure_reason_id = fields.Many2one('hr.departure.reason', string='Motivo de salida', ondelete='set null')
    user_id = fields.Many2one('res.users', string='Registrado por', required=True, ondelete='restrict')
    contract_id = fields.Many2one(CONTRACT_MODEL, string='Contrato', ondelete='set null', check_company=True)
    currency_id = fields.Many2one('res.currency', string='Moneda')
    previous_wage = fields.Monetary(string='Salario anterior', groups=HR_GROUP)
    new_wage = fields.Monetary(string='Salario nuevo', groups=HR_GROUP)


class HrEmployeeHistory(models.Model):
    _inherit = 'hr.employee'

    velatek_age = fields.Integer(string='Edad (años)', compute='_compute_velatek_age', groups=HR_GROUP)
    velatek_seniority_days = fields.Integer(
        string='Antigüedad acumulada (días)', compute='_compute_velatek_seniority', groups=HR_GROUP,
    )
    velatek_bank_holder = fields.Char(
        string='Titular de la cuenta', related='bank_account_id.acc_holder_name', readonly=True, groups=HR_GROUP,
    )
    velatek_movement_ids = fields.One2many(
        'hr.employee.velatek.movement', 'employee_id', domain=[('kind', '!=', 'salary')], groups=HR_GROUP,
    )
    velatek_salary_change_ids = fields.One2many(
        'hr.employee.velatek.movement', 'employee_id', domain=[('kind', '=', 'salary')], groups=HR_GROUP,
    )
    velatek_contract_terms_ids = fields.One2many(
        'hr.contract.terms', 'employee_id', groups=HR_GROUP, readonly=True,
    )
    velatek_contract_history_ids = fields.One2many(
        CONTRACT_MODEL, 'employee_id', context={'active_test': False}, groups=HR_GROUP, readonly=True,
    )
    velatek_loan_ids = fields.One2many('hr.employee.loan', 'employee_id', groups=HR_GROUP, readonly=True)
    velatek_benefit_ids = fields.One2many(
        'hr.sv.benefit', 'employee_id', groups='hr.group_hr_manager', readonly=True,
    )
    velatek_vacation_cycle_ids = fields.One2many(
        'hr.sv.vacation.cycle', 'employee_id', groups='hr.group_hr_manager', readonly=True,
    )

    @api.depends('birthday')
    @api.depends_context('tz')
    def _compute_velatek_age(self):
        today = fields.Date.context_today(self)
        for employee in self:
            employee.velatek_age = relativedelta(today, employee.birthday).years if employee.birthday else 0

    @api.depends(
        'active', 'departure_date', 'velatek_company_entry_date', 'contract_ids.state',
        'contract_ids.date_start', 'contract_ids.date_end', 'velatek_movement_ids.movement_date',
    )
    @api.depends_context('tz')
    def _compute_velatek_seniority(self):
        today = fields.Date.context_today(self)
        for employee in self:
            cutoff = today
            if not employee.active:
                exit_date = employee.departure_date or employee.velatek_movement_ids.filtered(
                    lambda event: event.kind == 'departure'
                )[:1].movement_date
                cutoff = min(today, exit_date or today)
            all_contracts = employee.with_context(active_test=False).contract_ids
            contracts = all_contracts.filtered(
                lambda contract: contract.state in ('open', 'close')
                and contract[CONTRACT_START] and contract[CONTRACT_START] <= cutoff
            )
            periods = [
                (contract[CONTRACT_START], min(contract[CONTRACT_END] or cutoff, cutoff))
                for contract in contracts
            ]
            if not all_contracts and employee.velatek_company_entry_date:
                periods.append((employee.velatek_company_entry_date, cutoff))
            covered_until = None
            days = 0
            for start, end in sorted(periods):
                if covered_until:
                    start = max(start, covered_until + timedelta(days=1))
                if start <= end:
                    days += (end - start).days + 1
                    covered_until = end
            employee.velatek_seniority_days = days

    def write(self, vals):
        job_fields = [field for field in JOB_FIELDS if field in vals]
        track_active = 'active' in vals
        if not job_fields and not track_active:
            return super().write(vals)

        self.check_access('write')
        old_active = {employee.id: employee.active for employee in self} if track_active else {}
        old_jobs = {employee.id: employee._velatek_job_snapshot(job_fields) for employee in self}
        result = super().write(vals)
        today = fields.Date.context_today(self)
        changes = []
        for employee in self:
            common = {'employee_id': employee.id, 'user_id': self.env.uid, 'movement_date': today}
            if track_active and old_active[employee.id] != employee.active:
                kind = 'rehire' if employee.active else 'departure'
                date = employee.departure_date if kind == 'departure' else today
                changes.append(dict(
                    common, kind=kind, movement_date=date or today,
                    departure_reason_id=employee.departure_reason_id.id if kind == 'departure' else False,
                ))
            current = employee._velatek_job_snapshot(job_fields)
            for kind, field_names in (
                ('job', ('job_id', 'job_title')),
                ('transfer', ('department_id', 'work_location_id')),
                ('manager', ('parent_id',)),
            ):
                lines = []
                for field in field_names:
                    before = old_jobs[employee.id].get(field)
                    after = current.get(field)
                    if before != after:
                        lines.append(_('%(field)s: %(before)s → %(after)s',
                                       field=employee._fields[field].string, before=before or '—', after=after or '—'))
                if lines:
                    changes.append(dict(common, kind=kind, details='\n'.join(lines)))
        if changes:
            self.env['hr.employee.velatek.movement'].sudo().create(changes)
        return result

    def _velatek_job_snapshot(self, field_names):
        self.ensure_one()
        return {
            field: self[field].display_name if self._fields[field].type == 'many2one' else self[field]
            for field in field_names
        }

    def action_velatek_rehire(self):
        self.ensure_one()
        self.check_access('write')
        if not self.env.su and not self.env.user.has_group('hr_contract.group_hr_contract_manager'):
            raise UserError(_('Solo un responsable de contratos puede recontratar empleados.'))
        if self.active:
            raise UserError(_('La recontratación se inicia desde un empleado archivado.'))
        if self.with_context(active_test=False).contract_ids.filtered(lambda contract: contract.state == 'open'):
            raise UserError(_('Cierre el contrato anterior antes de iniciar la recontratación.'))
        self.action_unarchive()
        action = self.env['ir.actions.actions']._for_xml_id('hr_contract.action_hr_contract')
        action.update(views=[(False, 'form')], view_mode='form', target='current', context={
            'default_employee_id': self.id,
            'default_company_id': self.company_id.id,
            'default_date_start': fields.Date.context_today(self),
            'default_resource_calendar_id': self.resource_calendar_id.id,
        })
        return action
