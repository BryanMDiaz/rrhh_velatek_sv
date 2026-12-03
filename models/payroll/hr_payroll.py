import json
"""Model for Payroll (Planilla) and Payroll Line (Línea de Planilla)."""
from odoo import api, fields, models, _
from odoo.exceptions import AccessError, ValidationError
from odoo.tools import float_compare
from ..operational_security import (
    USER, RESPONSIBLE, MANAGER, check_edit, check_create, check_write, require_group, check_workflow_write,
)
import calendar
from datetime import date

from ...compatibility import CONTRACT_MODEL, CONTRACT_START, CONTRACT_END


INCIDENT_EARNINGS_TYPES = {
    'overtime', 'night_work', 'holiday_work', 'weekly_rest_work',
    'bonus', 'commission', 'viaticos', 'other_income',
}


class HrPayroll(models.Model):
    _name = 'hr.payroll'
    _inherit = ['rrhh.velatek.company.scope']
    _check_company_auto = True

    _velatek_company_dependencies = (
        ('hr.payroll.line', 'payroll_id'),
        ('hr.payroll.payment.event', 'payroll_id'),
        ('hr.sv.benefit', 'payroll_id'),
        ('hr.sv.q25.batch', 'payroll_id'),
        ('hr.employee.loan.installment', 'payroll_id'),
    )
    _description = 'Planilla de Sueldos'
    _order = 'date_start desc, id desc'

    name = fields.Char(string='Nombre', required=True)
    company_id = fields.Many2one(
        'res.company', string='Compañía',
        default=lambda self: self.env.company, required=True,
        index=True,
    )
    date_start = fields.Date(string='Fecha Inicio', required=True, index=True)
    date_end = fields.Date(string='Fecha Fin', required=True, index=True)
    aguinaldo_payment_date = fields.Date(
        string='Fecha prevista de pago del aguinaldo', copy=False,
        help='Si queda vacía, se toma el fin del período. Verifique esta fecha antes de cerrar la planilla.',
    )
    payment_frequency = fields.Selection([
        ('monthly', 'Mensual'),
        ('biweekly', 'Quincenal'),
        ('weekly', 'Semanal'),
        ('fourteen_days', 'Catorcenal'),
        ('other', 'Otro')
    ], string='Frecuencia de pago', required=True, default='monthly')

    payroll_type = fields.Selection([
        ('regular', 'Planilla ordinaria'),
        ('professional_services', 'Servicios Profesionales'),
        ('complementary', 'Planilla complementaria'),
        ('adjustment', 'Ajuste'),
        ('retroactive', 'Retroactivo'),
        ('settlement', 'Liquidación'),
        ('bonus', 'Aguinaldo'),
        ('q25', 'Quincena 25'),
        ('vacation', 'Vacación'),
        ('extraordinary', 'Extraordinaria'),
        ('other', 'Otra'),
    ], string='Tipo de planilla', required=True, default='regular')

    is_test = fields.Boolean(string='De prueba', copy=False)

    prepayroll_id = fields.Many2one(
        'hr.prepayroll', string='Preplanilla origen',
        required=False, check_company=True,
        index=True,
    )

    data_source = fields.Selection([
        ('prepayroll', 'Desde preplanilla'),
        ('manual', 'Carga directa'),
        ('mixed', 'Mixta'),
    ], string='Origen de datos', compute='_compute_data_source', store=True, readonly=True)

    state = fields.Selection([
        ('draft', 'Borrador'),
        ('computed', 'Calculada'),
        ('validated', 'Validada'),
        ('closed', 'Cerrada'),
        ('cancelled', 'Cancelada'),
    ], string='Estado', default='draft', copy=False, required=True)

    line_ids = fields.One2many('hr.payroll.line', 'payroll_id', string='Líneas de planilla')
    notes = fields.Text(string='Notas')
    currency_id = fields.Many2one(related='company_id.currency_id')

    warning_message = fields.Char(compute='_compute_warning_message', store=False)

    _MONTH_NAMES = (
        '', 'Enero', 'Febrero', 'Marzo', 'Abril', 'Mayo', 'Junio',
        'Julio', 'Agosto', 'Septiembre', 'Octubre', 'Noviembre', 'Diciembre',
    )

    period_name = fields.Char(
        string='Período de planilla', compute='_compute_period_name',
        store=True, readonly=True, index=True,
    )

    period_title = fields.Char(string='Título del Período', compute='_compute_period_title', store=True)
    prepared_by_id = fields.Many2one('res.users', string='Elaborada por', default=lambda self: self.env.user)
    reviewed_by_id = fields.Many2one('res.users', string='Revisada por')
    approved_by_id = fields.Many2one('res.users', string='Autorizada por')
    prepared_employee_id = fields.Many2one('hr.employee', string='Elaborada por', copy=False, check_company=True)
    reviewed_employee_id = fields.Many2one('hr.employee', string='Revisada por', copy=False, check_company=True)
    approved_employee_id = fields.Many2one('hr.employee', string='Autorizada por', copy=False, check_company=True)

    @api.constrains('company_id', 'prepared_employee_id', 'reviewed_employee_id', 'approved_employee_id')
    def _check_signatory_company(self):
        for payroll in self:
            employees = payroll.prepared_employee_id | payroll.reviewed_employee_id | payroll.approved_employee_id
            if any(employee.company_id != payroll.company_id for employee in employees):
                raise ValidationError(_('Los empleados firmantes deben pertenecer a la compañía de la planilla.'))

    @api.depends('date_start', 'payment_frequency')
    def _compute_period_name(self):
        for record in self:
            ref_date = record.date_start
            if not ref_date:
                record.period_name = False
                continue

            month_year = '%s %s' % (
                self._MONTH_NAMES[ref_date.month], ref_date.year,
            )
            if record.payment_frequency == 'biweekly':
                half = 1 if ref_date.day <= 15 else 2
                record.period_name = 'Quincena %s - %s' % (half, month_year)
            elif record.payment_frequency == 'weekly':
                week = ref_date.isocalendar()[1]
                record.period_name = 'Semana %s - %s' % (week, month_year)
            elif record.payment_frequency == 'fourteen_days':
                record.period_name = 'Catorcena - %s' % month_year
            else:
                record.period_name = month_year

    _ALLOWED_TRANSITIONS = {
        'draft': {'computed', 'validated', 'cancelled'},
        'computed': {'draft', 'validated', 'cancelled'},
        'validated': {'draft', 'closed', 'cancelled'},
        'closed': set(),
        'cancelled': {'draft'},
    }

    @api.onchange('date_start', 'date_end', 'payment_frequency')
    def _onchange_check_dates_frequency(self):
        if not self.date_start or not self.date_end or not self.payment_frequency:
            return
            
        warning_msg = ""
        days = (self.date_end - self.date_start).days + 1
        
        if self.payment_frequency == 'weekly' and days != 7:
            warning_msg = f"Para frecuencia Semanal, el período seleccionado debe ser de exactamente 7 días. Actual: {days} días."
        elif self.payment_frequency == 'fourteen_days' and days != 14:
            warning_msg = f"Para frecuencia Catorcenal, el período seleccionado debe ser de exactamente 14 días. Actual: {days} días."
        elif self.payment_frequency == 'biweekly':
            last_day_of_month = calendar.monthrange(self.date_start.year, self.date_start.month)[1]
            if self.date_start.day == 1 and self.date_end.day == 15:
                pass
            elif self.date_start.day == 16 and self.date_end.day == last_day_of_month and self.date_start.month == self.date_end.month:
                pass
            else:
                warning_msg = "Para frecuencia Quincenal, las fechas válidas recomendadas son del 1 al 15 (Primera Quincena), o del 16 al último día del mes (Segunda Quincena)."
        elif self.payment_frequency == 'monthly':
            last_day_of_month = calendar.monthrange(self.date_start.year, self.date_start.month)[1]
            if self.date_start.day == 1 and self.date_end.day == last_day_of_month and self.date_start.month == self.date_end.month:
                pass
            else:
                warning_msg = "Para frecuencia Mensual, el período recomendado debe abarcar exactamente desde el día 1 hasta el último día del mes completo."
                
        if warning_msg:
            return {
                'warning': {
                    'title': 'Advertencia de Fechas y Frecuencia',
                    'message': warning_msg,
                }
            }

    @api.depends('date_start', 'date_end', 'payment_frequency')
    def _compute_period_title(self):
        months_es = {
            1: 'ENERO', 2: 'FEBRERO', 3: 'MARZO', 4: 'ABRIL', 5: 'MAYO', 6: 'JUNIO',
            7: 'JULIO', 8: 'AGOSTO', 9: 'SEPTIEMBRE', 10: 'OCTUBRE', 11: 'NOVIEMBRE', 12: 'DICIEMBRE'
        }
        freq_es = {
            'monthly': 'MES COMPLETO',
            'biweekly': 'QUINCENA',
            'weekly': 'SEMANA',
            'fourteen_days': 'CATORCENA',
            'other': 'PERÍODO'
        }
        for record in self:
            if not record.date_start:
                record.period_title = ''
                continue
            m = months_es.get(record.date_start.month, '')
            y = record.date_start.year
            if record.payment_frequency == 'biweekly':
                q_num = 1 if record.date_start.day <= 15 else 2
                freq_str = f"QUINCENA {q_num}"
            else:
                freq_str = freq_es.get(record.payment_frequency, 'PERÍODO')
            record.period_title = f"PLANILLA CORRESPONDIENTE AL MES DE {m} {freq_str} - {y}"

    @api.depends('payroll_type', 'prepayroll_id', 'is_test')
    def _compute_warning_message(self):
        for record in self:
            if record.payroll_type == 'regular' and not record.prepayroll_id:
                record.warning_message = record.env._(
                    "Esta planilla de prueba usa carga directa, que no incluye incidencias ni producción."
                    if record.is_test else
                    "La planilla ordinaria oficial requiere una preplanilla ordinaria cerrada del mismo período. "
                    "Vincúlela y cargue sus líneas antes de calcular."
                )
            else:
                record.warning_message = False

    @api.depends(
        'is_test', 'payroll_type', 'line_ids.employee_id.velatek_payment_method',
        'line_ids.employee_id.velatek_isss', 'line_ids.employee_id.velatek_afp_id',
        'line_ids.employee_id.velatek_nup',
    )
    def _compute_sv_employee_data_notice(self):
        for payroll in self:
            payroll.sv_employee_data_notice = False
            if payroll.is_test or payroll.payroll_type != 'regular':
                continue
            employees = payroll.line_ids.employee_id
            pending = employees.filtered(lambda employee: not employee.velatek_isss
                                         or not employee.velatek_afp_id or not employee.velatek_nup
                                         or not employee.velatek_payment_method)
            if pending:
                payroll.sv_employee_data_notice = self.env._(
                    'Revise afiliación ISSS, régimen previsional (AFP y NUP cuando apliquen) y forma de pago de: %s.',
                    ', '.join(pending.mapped('display_name')),
                )

    sv_employee_data_notice = fields.Text(
        compute='_compute_sv_employee_data_notice', groups='hr.group_hr_user',
    )

    @api.depends('prepayroll_id', 'line_ids.source_type')
    def _compute_data_source(self):
        for record in self:
            if record.prepayroll_id:
                record.data_source = 'prepayroll'
            else:
                sources = set(record.line_ids.mapped('source_type'))
                if len(sources) > 1:
                    record.data_source = 'mixed'
                elif 'prepayroll' in sources:
                    record.data_source = 'prepayroll'
                else:
                    record.data_source = 'manual'

    @api.onchange('prepayroll_id')
    def _onchange_prepayroll_id(self):
        if self.prepayroll_id:
            self.company_id = self.prepayroll_id.company_id
            self.date_start = self.prepayroll_id.date_start
            self.date_end = self.prepayroll_id.date_end
            self.payment_frequency = self.prepayroll_id.payment_frequency

    @api.constrains('date_start', 'date_end')
    def _check_dates(self):
        for record in self:
            if record.date_start and record.date_end and record.date_end < record.date_start:
                raise ValidationError(_("La fecha fin no puede ser anterior a la fecha inicio."))

    @api.constrains('prepayroll_id', 'company_id', 'payment_frequency', 'date_start', 'date_end', 'is_test')
    def _check_prepayroll_compatibility(self):
        for record in self:
            if not record.prepayroll_id:
                continue
            prep = record.prepayroll_id
            if prep.is_test != record.is_test:
                raise ValidationError(_('La planilla y su preplanilla deben tener el mismo modo de prueba.'))
            if prep.state != 'closed':
                raise ValidationError(_("Solo se pueden asociar preplanillas en estado Cerrado."))
            if prep.company_id != record.company_id:
                raise ValidationError(_("La preplanilla debe pertenecer a la misma compañía (%s).", record.company_id.name))
            if prep.payment_frequency != record.payment_frequency:
                raise ValidationError(_("La frecuencia de la preplanilla (%s) no coincide con la frecuencia de la planilla (%s).", prep.payment_frequency, record.payment_frequency))
            if prep.date_start > record.date_end or prep.date_end < record.date_start:
                raise ValidationError(_("El período de la preplanilla no es compatible con el período de la planilla."))

    _sql_constraints = [
        ('regular_prepayroll_uniq', '', 'La preplanilla ya está vinculada a una planilla ordinaria activa.'),
        ('official_period_uniq', '', 'Ya existe una planilla ordinaria oficial para esta compañía, período y frecuencia.'),
    ]

    def init(self):
        super().init()
        self.env.cr.execute("""
            CREATE UNIQUE INDEX IF NOT EXISTS hr_payroll_regular_prepayroll_uniq
            ON hr_payroll (prepayroll_id)
            WHERE prepayroll_id IS NOT NULL AND payroll_type = 'regular' AND state != 'cancelled'
        """)

        self.env.cr.execute("""
            CREATE UNIQUE INDEX IF NOT EXISTS hr_payroll_official_period_uniq
                ON hr_payroll (company_id, date_start, date_end, payment_frequency)
             WHERE payroll_type = 'regular' AND is_test IS NOT TRUE
               AND state IN ('computed', 'validated', 'closed')
        """)

    def _velatek_lock_payroll_operation(self):
        self.check_access('write')
        if self:
            self.env.cr.execute('SELECT id FROM hr_payroll WHERE id IN %s ORDER BY id FOR UPDATE', (tuple(self.ids),))
            self.env.cr.execute('UPDATE hr_payroll SET write_date = write_date WHERE id IN %s', (tuple(self.ids),))

    @api.constrains('prepayroll_id', 'payroll_type', 'state')
    def _check_unique_regular_prepayroll(self):
        for record in self:
            if record.prepayroll_id and record.payroll_type == 'regular' and record.state != 'cancelled':
                existing = self.search([
                    ('id', '!=', record.id),
                    ('prepayroll_id', '=', record.prepayroll_id.id),
                    ('payroll_type', '=', 'regular'),
                    ('state', '!=', 'cancelled'),
                ], limit=1)
                if existing:
                    raise ValidationError(_(
                        "La preplanilla '%(prep_name)s' ya está vinculada a la planilla ordinaria '%(payroll_name)s'.",
                        prep_name=record.prepayroll_id.name,
                        payroll_name=existing.name,
                    ))

    @api.constrains('state')
    def _check_official_regular_payroll_origin(self):
        for payroll in self.filtered(lambda record: (
            record.payroll_type == 'regular' and not record.is_test
            and record.state in ('computed', 'validated', 'closed')
        )):
            payroll._validate_official_regular_payroll_origin()

    def _validate_official_regular_payroll_origin(self):
        self.ensure_one()
        prep = self.prepayroll_id
        if (not prep or prep.state != 'closed' or prep.is_test or prep.prepayroll_type != 'regular'
                or prep.company_id != self.company_id or prep.payment_frequency != self.payment_frequency
                or prep.date_start != self.date_start or prep.date_end != self.date_end):
            raise ValidationError(_(
                'La planilla ordinaria oficial requiere una preplanilla ordinaria oficial cerrada '
                'de la misma compañía, frecuencia y fechas exactas.'
            ))
        prep._check_dates()
        source_lines = self.line_ids.mapped('prepayroll_line_id')
        if (not prep.line_ids or set(source_lines.ids) != set(prep.line_ids.ids)
                or len(self.line_ids) != len(prep.line_ids)
                or any(line.source_type != 'prepayroll' for line in self.line_ids)):
            raise ValidationError(_('Cargue todas las líneas desde la preplanilla de origen, una vez por cada empleado y contrato.'))

        for line in self.line_ids:
            source_values = line.prepayroll_line_id._get_payroll_line_values()
            for field, expected in source_values.items():
                if field in ('sequence', 'department_id', 'job_id'):
                    continue
                actual = line[field]
                kind = line._fields[field].type
                if kind == 'many2one':
                    different = (actual.id or False) != expected
                elif kind == 'many2many':
                    different = set(actual.ids) != set(expected[0][2])
                elif kind == 'monetary':
                    different = self.currency_id.compare_amounts(actual, expected)
                elif kind == 'float':
                    different = float_compare(actual, expected, precision_digits=6)
                else:
                    different = actual != expected
                if different:
                    raise ValidationError(_(
                        '%(employee)s: «%(field)s» difiere de la preplanilla. Vuelva a cargar sus líneas.',
                        employee=line.employee_id.display_name, field=line._fields[field].string,
                    ))

    @api.model_create_multi
    def create(self, vals_list):
        check_create(self, vals_list)
        return super().create(vals_list)

    def _operational_metadata_fields(self):
        return set()

    def write(self, vals):
        return self._write_operational_values(vals)

    def _write_operational_values(self, vals, *, from_workflow=False):
        check_workflow_write(self, vals, from_workflow)
        if 'is_test' in vals and any(record.is_test != bool(vals['is_test']) for record in self):
            raise ValidationError(_('Seleccione el modo de prueba al crear la planilla.'))
        if {'reviewed_by_id', 'approved_by_id'}.intersection(vals) and not from_workflow and not self.env.su:
            raise AccessError(_('Los responsables de revisión y autorización se registran al ejecutar la acción.'))
        allowed = {'state', 'reviewed_by_id', 'approved_by_id', 'reviewed_employee_id', 'approved_employee_id'}
        allowed |= self._operational_metadata_fields()
        if set(vals) - allowed and self.filtered(lambda payroll: payroll.state in ('validated', 'closed')):
            raise ValidationError(_('La planilla está validada o cerrada. No puede modificar sus datos de pago.'))
        if {'reviewed_employee_id', 'approved_employee_id'} & vals.keys() and self.filtered(lambda payroll: payroll.state == 'closed'):
            raise ValidationError(_('No se pueden cambiar los firmantes de una planilla cerrada.'))
        if 'state' in vals:
            target_state = vals['state']
            if target_state in ('validated', 'closed'):
                self.filtered(lambda period: not period.is_test).line_ids.contract_id._velatek_lock_payroll_inputs()
            for payroll in self:
                if (
                    target_state != payroll.state
                    and target_state not in self._ALLOWED_TRANSITIONS.get(payroll.state, set())
                ):
                    raise ValidationError(_(
                        "No se permite cambiar la planilla de '%(current_state)s' a '%(target_state)s'.",
                        current_state=payroll.state,
                        target_state=target_state,
                    ))
        check_write(self, vals)
        return super().write(vals)

    def unlink(self):
        for record in self:
            if record.state in ('validated', 'closed'):
                raise ValidationError(_("No se pueden eliminar planillas validadas o cerradas."))
        check_edit(self)
        return super().unlink()

    # ─── Workflows ────────────────────────────────────────────────────────────

    def action_load_employees(self):
        require_group(self, USER)
        self.ensure_one()
        if self.state not in ('draft', 'computed'):
            raise ValidationError(_("Solo se pueden cargar empleados en estado Borrador o Calculada."))

        if self.payroll_type == 'q25':
            raise ValidationError(_('Genere la Quincena 25 desde la ficha de prestaciones.'))
        if self.prepayroll_id:
            return self.action_load_from_prepayroll()

        domain = [
            '|', ('state', '=', 'open'), '&', ('state', '=', 'close'), (CONTRACT_END, '!=', False),
            ('company_id', '=', self.company_id.id),
            '|', (CONTRACT_START, '<=', self.date_end), (CONTRACT_START, '=', False),
            '|', (CONTRACT_END, '>=', self.date_start), (CONTRACT_END, '=', False),
        ]

        if self.payroll_type == 'professional_services':
            domain.append(('employee_id.velatek_employment_type', '=', 'professional_services'))
        else:
            domain.append(('employee_id.velatek_employment_type', '!=', 'professional_services'))
        if self.payment_frequency:
            domain = ['&'] + domain + ['|', ('velatek_payment_frequency', '=', self.payment_frequency), ('velatek_payment_frequency', '=', False)]

        contracts = self.env[CONTRACT_MODEL].search(domain)
        existing_contracts = self.line_ids.mapped('contract_id')
        new_contracts = contracts - existing_contracts

        loan_domain = [
            ('loan_id.employee_id', 'in', new_contracts.mapped('employee_id').ids),
            ('loan_id.contract_id', 'in', new_contracts.ids),
            ('state', 'in', ['pending', 'scheduled']),
            ('scheduled_date', '>=', self.date_start),
            ('scheduled_date', '<=', self.date_end),
            ('loan_id.state', '=', 'active'),
            ('loan_id.advance_prepayroll_id', '=', False),
        ]
        all_candidate_installments = self.env['hr.employee.loan.installment'].search(loan_domain)
        installments_by_key = {}
        for inst in all_candidate_installments:
            key = (inst.loan_id.employee_id.id, inst.loan_id.contract_id.id)
            if key not in installments_by_key:
                installments_by_key[key] = self.env['hr.employee.loan.installment']
            installments_by_key[key] |= inst

        lines_to_create = []
        for idx, contract in enumerate(new_contracts, len(existing_contracts) + 1):
            start_date = max(contract[CONTRACT_START], self.date_start) if contract[CONTRACT_START] else self.date_start
            end_date = min(contract[CONTRACT_END], self.date_end) if contract[CONTRACT_END] else self.date_end
            if end_date >= start_date:
                days_to_pay = (end_date - start_date).days + 1
            else:
                days_to_pay = 0

            base_wage, period_wage = contract._velatek_wage_for_period(
                self.date_start, self.date_end, self.payment_frequency,
            )

            key = (contract.employee_id.id, contract.id)
            candidate_installments = installments_by_key.get(key, self.env['hr.employee.loan.installment'])
            loan_deduction_amount = sum(candidate_installments.mapped('remaining_amount'))

            lines_to_create.append((0, 0, {
                'sequence': idx,
                'employee_id': contract.employee_id.id,
                'contract_id': contract.id,
                'department_id': contract.department_id.id if contract.department_id else contract.employee_id.department_id.id,
                'job_id': contract.job_id.id,
                'remuneration_mode': contract.velatek_remuneration_mode or 'fixed',
                'base_wage': base_wage,
                'days_to_pay': days_to_pay,
                'worked_days': days_to_pay,
                'period_wage': period_wage,
                'loan_deduction_amount': loan_deduction_amount,
                'loan_installment_ids': [(6, 0, candidate_installments.ids)],
                'source_type': 'manual',
                'prepayroll_line_id': False,
            }))

        if lines_to_create:
            self.write({'line_ids': lines_to_create})
            self.line_ids._compute_preliminary_totals()

        return True

    def action_load_from_prepayroll(self):
        require_group(self, USER)
        self.ensure_one()
        if not self.prepayroll_id:
            raise ValidationError(_("No hay una preplanilla asociada."))
        if self.prepayroll_id.state != 'closed':
            raise ValidationError(_("La preplanilla debe estar en estado Cerrado."))

        self.line_ids.unlink()

        valid_pre_lines = self.prepayroll_id.line_ids.filtered(lambda l: l.employee_id and l.contract_id)
        lines_to_create = []
        for idx, pre_line in enumerate(valid_pre_lines, 1):
            lines_to_create.append((0, 0, pre_line._get_payroll_line_values(idx)))

        if lines_to_create:
            self.write({'line_ids': lines_to_create})
            self.line_ids._compute_preliminary_totals()

    def _manual_lines_with_dated_terms(self):
        self.ensure_one()
        if self.payroll_type == 'q25':
            return self.env['hr.payroll.line']
        return self.line_ids.filtered(lambda line: line.source_type == 'manual' and line.contract_id.velatek_terms_ids)

    def action_compute(self):
        require_group(self, RESPONSIBLE)
        for record in self:
            if record.state not in ('draft', 'computed'):
                raise ValidationError(_("Solo se pueden calcular planillas en estado Borrador o Calculada."))
            if record.prepayroll_id and (not record.line_ids or any(line.source_type != 'prepayroll' for line in record.line_ids)):
                record.action_load_from_prepayroll()
            for line in record._manual_lines_with_dated_terms():
                base_wage, period_wage = line.contract_id._velatek_wage_for_period(
                    record.date_start, record.date_end, record.payment_frequency,
                )
                line.write({'base_wage': base_wage, 'period_wage': period_wage})
            record.line_ids._compute_preliminary_totals()
            record._write_operational_values({'state': 'computed'}, from_workflow=True)

    @api.constrains('state', 'payroll_type', 'company_id', 'date_start', 'date_end', 'prepayroll_id', 'is_test')
    def _check_q25_source(self):
        for payroll in self:
            if payroll.state not in ('computed', 'validated', 'closed'):
                continue
            # Payroll approvers need to verify the source without gaining access to other benefit records.
            cases = self.env['hr.sv.benefit'].sudo().search([('payroll_id', '=', payroll.id)])
            if not cases and payroll.payroll_type != 'q25':
                continue
            by_employee = {case.employee_id.id: case for case in cases}
            if (not cases or payroll.payroll_type != 'q25' or payroll.prepayroll_id or payroll.is_test
                    or len(by_employee) != len(cases) or len(payroll.line_ids) != len(cases)
                    or set(payroll.line_ids.employee_id.ids) != set(by_employee)):
                raise ValidationError(_('La Quincena 25 debe coincidir con las fichas que la originaron.'))
            for line in payroll.line_ids:
                case = by_employee[line.employee_id.id]
                if (case.kind != 'q25' or case.company_id != payroll.company_id
                        or case.contract_id != line.contract_id
                        or (case.contract_id[CONTRACT_END] and case.contract_id[CONTRACT_END] < case.benefit_date)
                        or case.benefit_date != payroll.date_start
                        or case.benefit_date != payroll.date_end
                        or payroll.currency_id.compare_amounts(case.q25_amount, line.bonus_amount)
                        or payroll.currency_id.compare_amounts(case.q25_amount, line.total_earned)
                        or payroll.currency_id.compare_amounts(case.q25_amount, line.total_to_settle)
                        or line.loan_installment_ids or any(line[field] for field in (
                            'total_deductions', 'salary_advance_amount', 'outside_payment_amount', 'period_wage',
                            'production_amount', 'viaticos_amount', 'overtime_amount', 'night_overtime_amount',
                            'night_work_amount', 'holiday_work_amount', 'holiday_amount', 'vacation_amount',
                            'weekly_rest_work_amount', 'commission_amount', 'other_income', 'absence_amount',
                            'sick_ordinary_amount', 'sick_employer_amount',
                        ))):
                    raise ValidationError(_('Cada persona de Quincena 25 debe recibir íntegro el importe de su ficha.'))

    def _aguinaldo_exemption_limit(self, payment_date):
        self.ensure_one()
        if (self.payroll_type == 'bonus' and payment_date and self.currency_id == self.env.ref('base.USD')
                and date(2026, 10, 1) <= payment_date <= date(2026, 12, 20)):
            return 1500.0
        return 0.0

    def _check_aguinaldo_actual_payment(self, payment_date):
        self.ensure_one()
        if self.payroll_type != 'bonus':
            return
        limit = self._aguinaldo_exemption_limit(payment_date)
        if any(
                self.currency_id.compare_amounts(line.aguinaldo_exempt_amount, min(limit, max(0, line.bonus_amount)))
                or (line.aguinaldo_exempt_amount and
                    self.currency_id.compare_amounts(line.isr_taxable_base + line.aguinaldo_exempt_amount, line.total_earned) > 0)
                for line in self.line_ids):
            raise ValidationError(_('La fecha real cambia la exención del aguinaldo o la planilla se cerró con el cálculo anterior. Coordine la corrección con Contabilidad antes de registrarla.'))

    @api.constrains('state', 'line_ids')
    def _check_ready_to_finalize(self):
        for payroll in self.filtered(lambda record: record.state in ('validated', 'closed')):
            if not payroll.line_ids:
                raise ValidationError(_('Agregue al menos una línea antes de validar o cerrar la planilla.'))
            payroll.line_ids._check_contract_employee()
            payroll._check_nonnegative_payable()
            if payroll.payroll_type == 'bonus':
                if len(payroll.line_ids.employee_id) != len(payroll.line_ids):
                    raise ValidationError(_('Registre una sola línea de aguinaldo por empleado en la planilla.'))
                if payroll.line_ids.filtered('aguinaldo_isr_review_needed'):
                    raise ValidationError(_('Verifique el ISR del excedente junto con el salario del mes e indique el respaldo en la línea.'))

    def _check_nonnegative_payable(self):
        for payroll in self:
            invalid = payroll.line_ids.filtered(lambda line: any(
                payroll.currency_id.compare_amounts(amount, 0) < 0
                for amount in (line.net_before_advance, line.payment_amount, line.total_to_settle)
            ))
            if invalid:
                raise ValidationError(_(
                    'Hay líneas con neto o importe a liquidar negativo. Revise descuentos, anticipos y pagos por fuera de: %s.',
                    ', '.join(invalid.employee_id.mapped('display_name')),
                ))

    @api.constrains('state')
    def _check_minimum_wage_on_validation(self):
        for period in self.filtered(lambda record: record.state in ('validated', 'closed')):
            period.line_ids._validate_period_minimum_wages(period)

    def action_validate(self):
        require_group(self, RESPONSIBLE)
        self._velatek_lock_payroll_operation()
        if self.filtered(lambda row: not row.is_test):
            self.env.cr.execute('''
                UPDATE ir_model SET write_date = write_date
                 WHERE id IN (
                     SELECT id FROM ir_model WHERE model IN %s ORDER BY id FOR UPDATE
                 )
            ''', ((
                'hr.sv.isr.table', 'hr.sv.labor.rate', 'hr.sv.legal.policy', 'hr.sv.minimum.wage',
                'hr.sv.pension.parameter', 'hr.sv.social.security.parameter',
            ),))
        self.env['hr.incident.concept']._velatek_lock_concept_companies(self.filtered(lambda row: not row.is_test).company_id.ids)
        for record in self:
            if record.state != 'computed':
                raise ValidationError(_("Solo se pueden validar planillas en estado Calculada."))
            if not record.is_test:
                for line in record._manual_lines_with_dated_terms():
                    expected_wage, expected_period = line.contract_id._velatek_wage_for_period(
                        record.date_start, record.date_end, record.payment_frequency,
                    )
                    if (record.currency_id.compare_amounts(line.base_wage, expected_wage)
                            or record.currency_id.compare_amounts(line.period_wage, expected_period)):
                        raise ValidationError(_('Vuelva a calcular la planilla para aplicar las vigencias salariales.'))
            record.line_ids._velatek_check_concept_snapshots()
            reviewed = {line.id: line.formula_snapshot for line in record.line_ids} if record.review_requested else {}
            record.line_ids._compute_preliminary_totals()
            if reviewed and any(line.formula_snapshot != reviewed[line.id] for line in record.line_ids):
                raise ValidationError(_('Los parámetros del cálculo cambiaron. Devuelva a borrador y recalcule antes de aprobar.'))
            record._write_operational_values({
                'state': 'validated', 'reviewed_by_id': self.env.uid,
            }, from_workflow=True)
            if not record.is_test:
                record._velatek_reserve_concepts()

    def action_close(self):
        require_group(self, MANAGER)
        self._velatek_lock_payroll_operation()
        for record in self:
            if record.state != 'validated':
                raise ValidationError(_("Solo se pueden cerrar planillas en estado Validada."))
            record._write_operational_values({
                'state': 'closed', 'approved_by_id': record.approved_by_id.id or self.env.uid,
            }, from_workflow=True)
            
            if record.is_test:
                continue

            date = record.payment_date or record.date_end
            for line in record.line_ids:
                currency = line.currency_id
                pending = line.loan_installment_ids.filtered(lambda inst: inst.state in ('pending', 'scheduled'))
                if currency.compare_amounts(sum(pending.mapped('remaining_amount')), line.loan_deduction_amount):
                    raise ValidationError(_('Los saldos de las cuotas cambiaron. Revise la planilla antes de cerrar.'))
                for installment in pending:
                    installment._velatek_apply_installment_payment(installment.remaining_amount, date, line=line)

    def _velatek_reserve_concepts(self):
        self.ensure_one()
        values = [
            {'payroll_line_id': line.id, 'assignment_id': entry['assignment'], 'exclusive': not entry['recurring']}
            for line in self.line_ids for entry in line.concept_snapshot or ()
        ]
        if values:
            self.env['hr.payroll.concept.reservation'].sudo().create(values)

    def action_draft(self):
        require_group(self, MANAGER)
        for record in self:
            if record.state == 'closed':
                raise ValidationError(_("No se puede volver a borrador una planilla cerrada."))
            record._write_operational_values({'state': 'draft'}, from_workflow=True)

    def action_cancel(self):
        require_group(self, MANAGER)
        for record in self:
            if record.state == 'closed':
                raise ValidationError(_("No se puede cancelar una planilla cerrada."))
            record._write_operational_values({'state': 'cancelled'}, from_workflow=True)

    def action_view_prepayroll(self):
        self.ensure_one()
        if not self.prepayroll_id:
            return
        return {
            'type': 'ir.actions.act_window',
            'name': 'Preplanilla origen',
            'res_model': 'hr.prepayroll',
            'res_id': self.prepayroll_id.id,
            'view_mode': 'form',
            'target': 'current',
        }


class HrPayrollLine(models.Model):
    _name = 'hr.payroll.line'
    _inherit = ['hr.sv.minimum.wage.review', 'rrhh.velatek.company.scope']
    _check_company_auto = True
    _description = 'Línea de Planilla'
    _order = 'department_id, sequence, id'

    payroll_id = fields.Many2one('hr.payroll', string='Planilla', ondelete='cascade', required=True, check_company=True, index=True)
    employee_id = fields.Many2one('hr.employee', string='Empleado', required=True, check_company=True, index=True)
    contract_id = fields.Many2one(CONTRACT_MODEL, string='Contrato', required=True, check_company=True, index=True)
    department_id = fields.Many2one('hr.department', string='Departamento', related='employee_id.department_id', store=True, readonly=False, check_company=True)
    job_id = fields.Many2one('hr.job', string='Puesto', check_company=True)
    payroll_type = fields.Selection(related='payroll_id.payroll_type', string='Tipo de planilla', store=True)

    source_type = fields.Selection([
        ('prepayroll', 'Desde preplanilla'),
        ('manual', 'Carga manual'),
    ], string='Origen de línea', default='manual', required=True)

    prepayroll_line_id = fields.Many2one('hr.prepayroll.line', string='Línea de preplanilla origen', check_company=True)

    remuneration_mode = fields.Selection([
        ('fixed', 'Salario fijo'),
        ('production', 'Por producción'),
        ('mixed', 'Mixto')
    ], string='Modalidad')

    sequence = fields.Integer(string='No.', default=10)

    # Base salarial y días
    base_wage = fields.Monetary(string='Sueldo Mensual')
    monthly_wage = fields.Monetary(string='Sueldo Mensual (Ref)', related='base_wage', readonly=True)

    viaticos_amount = fields.Monetary(string='Viático')
    viatic_amount = fields.Monetary(string='Viático (Ref)', related='viaticos_amount', readonly=False)

    days_to_pay = fields.Float(string='Días a Pagar')
    worked_days = fields.Float(string='Días Trabajados', compute='_compute_worked_days', inverse='_inverse_worked_days', store=True)
    extra_days = fields.Float(string='Días Extras', default=0.0)
    holiday_days = fields.Float(string='Asueto (Días)', default=0.0)

    period_wage = fields.Monetary(string='Valor')
    period_salary_amount = fields.Monetary(string='Valor (Ref)', related='period_wage', readonly=False)
    daily_salary = fields.Monetary(string='Salario por Día', compute='_compute_daily_salary', store=True, readonly=False)

    # Producción
    production_quantity = fields.Float(string='Producción (Cant.)')
    production_unit = fields.Selection([
        ('sqm', 'Metro cuadrado (m²)'),
        ('linear_meter', 'Metro lineal'),
        ('unit', 'Unidad'),
        ('day', 'Día'),
        ('other', 'Otro')
    ], string='Unidad Prod.')
    production_rate = fields.Monetary(string='Tarifa Prod.')
    production_amount = fields.Monetary(string='Producción $')

    # Devengos adicionales
    holiday_amount = fields.Monetary(string='Asueto $')
    vacation_amount = fields.Monetary(string='Vacación $', default=0.0)

    overtime_hours = fields.Float(string='Horas Extra Diurnas')
    overtime_amount = fields.Monetary(string='Extra Diurna $')
    
    night_overtime_hours = fields.Float(string='Horas Extra Nocturnas')
    night_overtime_amount = fields.Monetary(string='Extra Nocturna $')

    night_work_hours = fields.Float(string='Horas Nocturnas Ord.')
    night_work_amount = fields.Monetary(string='Nocturnidad $')

    holiday_work_hours = fields.Float(string='Horas Asueto Trab.')
    holiday_work_amount = fields.Monetary(string='Importe Asueto Trab.')

    weekly_rest_work_hours = fields.Float(string='Horas Descanso Trab.')
    weekly_rest_work_amount = fields.Monetary(string='Descanso Trab. $')

    bonus_amount = fields.Monetary(string='Bonos')
    aguinaldo_exempt_amount = fields.Monetary(string='Aguinaldo exento de ISR', compute='_compute_aguinaldo_breakdown')
    aguinaldo_taxable_amount = fields.Monetary(string='Aguinaldo gravado', compute='_compute_aguinaldo_breakdown')
    aguinaldo_isr_review_needed = fields.Boolean(string='ISR de aguinaldo por revisar', compute='_compute_aguinaldo_breakdown')
    aguinaldo_isr_reference = fields.Char(string='Respaldo de revisión del ISR de aguinaldo')
    aguinaldo_isr_verified_amount = fields.Monetary(string='ISR de aguinaldo verificado')

    isr_recalc_reference = fields.Char(string='Respaldo del recálculo de ISR', copy=False)
    isr_recalc_withholding = fields.Monetary(string='Retención de ISR según recálculo', copy=False)

    @api.constrains('isr_recalc_reference', 'isr_recalc_withholding', 'payroll_id')
    def _check_isr_recalc_withholding(self):
        for line in self:
            if line.isr_recalc_reference or line.isr_recalc_withholding:
                payroll = line.payroll_id
                if (not (line.isr_recalc_reference or '').strip() or line.isr_recalc_withholding < 0
                        or payroll.is_test or payroll.payroll_type != 'regular'
                        or not payroll.date_end or not self.env['hr.sv.legal.policy']._isr_recalculation_month(
                            payroll.date_end, payroll.company_id)):
                    raise ValidationError(_('El recálculo requiere respaldo y una planilla ordinaria oficial de un mes de recálculo vigente.'))

    commission_amount = fields.Monetary(string='Comisiones')
    viaticos_amount = fields.Monetary(string='Viáticos')
    other_income = fields.Monetary(string='Otros Ingresos')

    # Total Devengado
    total_earned = fields.Monetary(string='Total Devengado', compute='_compute_preliminary_totals', store=True)
    preliminary_earnings_total = fields.Monetary(string='Devengos preliminares', related='total_earned', store=True)

    # Bases Legales
    isss_taxable_base = fields.Monetary(string='Base ISSS', compute='_compute_preliminary_totals', store=True, readonly=False)
    afp_taxable_base = fields.Monetary(string='Base AFP', compute='_compute_preliminary_totals', store=True, readonly=False)
    isr_taxable_base = fields.Monetary(string='Base ISR', compute='_compute_preliminary_totals', store=True, readonly=False)

    # Descuentos legales (estructurales) y Snapshots de Parámetros
    isss_employee_amount = fields.Monetary(string='ISSS', compute='_compute_preliminary_totals', store=True, readonly=False)
    isss_parameter_id = fields.Many2one('hr.sv.social.security.parameter', string='Parámetro ISSS', compute='_compute_preliminary_totals', store=True, readonly=False)
    isss_rate_snapshot = fields.Float(string='Snapshot Tasa ISSS Empleado (%)', compute='_compute_preliminary_totals', store=True, readonly=False)
    isss_employer_rate_snapshot = fields.Float(string='Snapshot Tasa ISSS Patrono (%)', compute='_compute_preliminary_totals', store=True, readonly=False)

    afp_employee_amount = fields.Monetary(string='AFP', compute='_compute_preliminary_totals', store=True, readonly=False)
    afp_parameter_id = fields.Many2one('hr.sv.pension.parameter', string='Parámetro AFP', compute='_compute_preliminary_totals', store=True, readonly=False)
    afp_rate_snapshot = fields.Float(string='Snapshot Tasa AFP Empleado (%)', compute='_compute_preliminary_totals', store=True, readonly=False)
    afp_employer_rate_snapshot = fields.Float(string='Snapshot Tasa AFP Patrono (%)', compute='_compute_preliminary_totals', store=True, readonly=False)

    income_tax_amount = fields.Monetary(string='Renta', compute='_compute_preliminary_totals', store=True, readonly=False)
    isr_table_id = fields.Many2one('hr.sv.isr.table', string='Tabla ISR', compute='_compute_preliminary_totals', store=True, readonly=False)
    isr_bracket_id = fields.Many2one('hr.sv.isr.bracket', string='Tramo ISR Aplicado', compute='_compute_preliminary_totals', store=True, readonly=False)
    isr_rate_snapshot = fields.Float(string='Snapshot Tasa ISR (%)', compute='_compute_preliminary_totals', store=True, readonly=False)
    isr_fixed_fee_snapshot = fields.Float(string='Snapshot Cuota Fija ISR', compute='_compute_preliminary_totals', store=True, readonly=False)
    isr_excess_over_snapshot = fields.Float(string='Snapshot Exceso ISR', compute='_compute_preliminary_totals', store=True, readonly=False)

    # Ausencias y deducciones
    absence_days = fields.Float(string='Días Ausente')
    absence_hours = fields.Float(string='Horas Ausente')
    absence_amount = fields.Monetary(string='Descuento Ausencias')

    paid_leave_days = fields.Float(string='Perm. c/goce (días)')
    paid_leave_hours = fields.Float(string='Perm. c/goce (horas)')
    sick_leave_days = fields.Float(string='Incapacidad (días)')
    sick_leave_hours = fields.Float(string='Incapacidad (horas)')
    sick_ordinary_amount = fields.Monetary(string='Salario ordinario sustituido por incapacidad', readonly=True)
    sick_employer_amount = fields.Monetary(string='Incapacidad a cargo del empleador', readonly=True)
    sick_isss_amount = fields.Monetary(string='Subsidio ISSS (informativo)', readonly=True)
    suspension_days = fields.Float(string='Suspensión (días)')
    suspension_hours = fields.Float(string='Suspensión (horas)')
    deduction_amount = fields.Monetary(string='Deducciones Generales')

    other_withholdings_amount = fields.Monetary(string='Otras Retenciones', default=0.0)
    other_deductions_amount = fields.Monetary(string='Otras Deducciones (Ref)', related='deduction_amount', readonly=False)

    loan_installment_ids = fields.Many2many(
        'hr.employee.loan.installment',
        'hr_payroll_line_loan_rel',
        'line_id',
        'installment_id',
        string='Cuotas de Préstamo', check_company=True,
    )
    loan_deduction_amount = fields.Monetary(string='Préstamos')

    # Total Descuentos
    total_deductions = fields.Monetary(string='Total Descuentos', compute='_compute_preliminary_totals', store=True)
    preliminary_deductions_total = fields.Monetary(string='Descuentos preliminares', related='total_deductions', store=True)

    # Pago y Total a Liquidar
    net_before_advance = fields.Monetary(string='Neto del período antes del anticipo', compute='_compute_preliminary_totals', store=True)
    salary_advance_amount = fields.Monetary(string='Salario ya anticipado', readonly=True, copy=False)
    payment_amount = fields.Monetary(string='Pago', compute='_compute_preliminary_totals', store=True)
    preliminary_balance = fields.Monetary(string='Balance preliminar', related='payment_amount', store=True)
    gross_total = fields.Monetary(string='Total preliminar', related='payment_amount', store=True)

    outside_payment_amount = fields.Monetary(string='Pago por Fuera', default=0.0)
    total_to_settle = fields.Monetary(string='Total a Liquidar', compute='_compute_preliminary_totals', store=True)

    notes = fields.Char(string='Notas')
    state = fields.Selection(related='payroll_id.state', string='Estado Planilla', store=True)

    company_id = fields.Many2one(related='payroll_id.company_id', store=True, index=True)
    currency_id = fields.Many2one(related='company_id.currency_id')

    @api.depends('days_to_pay')
    def _compute_worked_days(self):
        for line in self:
            line.worked_days = line.days_to_pay or 0.0

    def _inverse_worked_days(self):
        for line in self:
            line.days_to_pay = line.worked_days or 0.0

    @api.depends('base_wage', 'period_wage', 'worked_days')
    def _compute_daily_salary(self):
        for line in self:
            if line.base_wage:
                line.daily_salary = line.base_wage / 30.0
            elif line.period_wage and line.worked_days:
                line.daily_salary = line.period_wage / line.worked_days
            else:
                line.daily_salary = 0.0

    @api.constrains('employee_id', 'contract_id')
    def _check_contract_employee(self):
        if any(line.contract_id.employee_id != line.employee_id for line in self):
            raise ValidationError(_('El contrato debe pertenecer al empleado indicado en la línea de planilla.'))

    def _check_payroll_editable(self, payrolls=None):
        payrolls = payrolls if payrolls is not None else self.mapped('payroll_id')
        if payrolls.filtered(lambda payroll: payroll.state in ('validated', 'closed')):
            raise ValidationError(_('No puede agregar, modificar ni eliminar líneas de una planilla validada o cerrada.'))

    @api.model_create_multi
    def create(self, vals_list):
        require_group(self, USER)
        if any({'isr_recalc_reference', 'isr_recalc_withholding'} & vals.keys() for vals in vals_list):
            require_group(self, MANAGER)
        payroll_ids = {vals.get('payroll_id') or self.env.context.get('default_payroll_id') for vals in vals_list}
        self._check_payroll_editable(self.env['hr.payroll'].browse([pid for pid in payroll_ids if pid]))
        return super().create(vals_list)

    def write(self, vals):
        require_group(self, USER)
        if {'isr_recalc_reference', 'isr_recalc_withholding'} & vals.keys():
            require_group(self, MANAGER)
        self._check_payroll_editable()
        if vals.get('payroll_id'):
            self._check_payroll_editable(self.env['hr.payroll'].browse(vals['payroll_id']))
        return super().write(vals)

    def unlink(self):
        require_group(self, USER)
        self._check_payroll_editable()
        return super().unlink()

    concept_snapshot = fields.Json(string='Conceptos aplicados', compute='_compute_preliminary_totals', store=True)
    formula_snapshot = fields.Json(string='Fórmula y parámetros', compute='_compute_preliminary_totals', store=True)
    isss_employer_amount = fields.Monetary(string='ISSS patronal', compute='_compute_preliminary_totals', store=True)
    afp_employer_amount = fields.Monetary(string='AFP patronal', compute='_compute_preliminary_totals', store=True)
    concept_employer_amount = fields.Monetary(string='Otras aportaciones patronales', compute='_compute_preliminary_totals', store=True)

    formula_audit_text = fields.Text(string='Fórmula y parámetros', compute='_compute_concept_audit_text')
    concept_audit_text = fields.Text(string='Detalle de conceptos', compute='_compute_concept_audit_text')

    @api.depends('concept_snapshot', 'formula_snapshot')
    def _compute_concept_audit_text(self):
        for line in self:
            line.formula_audit_text = json.dumps(line.formula_snapshot, ensure_ascii=False, indent=2) if line.formula_snapshot else False
            line.concept_audit_text = '\n'.join(
                f"{item['code']} · {item['name']}: {item['amount']} {line.currency_id.name}"
                for item in line.concept_snapshot or ()
            ) or False

    def _velatek_get_concept_snapshots(self):
        assignments = self.env['hr.payroll.concept.assignment']
        reservations = self.env['hr.payroll.concept.reservation'].sudo()
        output = {}
        for payroll, lines in self.grouped('payroll_id').items():
            if not payroll.date_start or not payroll.date_end or not payroll.company_id:
                continue
            applicable = assignments.search([
                ('company_id', '=', payroll.company_id.id), ('contract_id', 'in', lines.contract_id.ids),
                ('payroll_type', '=', payroll.payroll_type), ('state', '=', 'approved'),
                ('concept_id.active', '=', True), ('concept_id.payroll_kind', '!=', False),
                ('date_from', '<=', payroll.date_end),
                '|', ('date_to', '=', False), ('date_to', '>=', payroll.date_start),
                '|', ('concept_id.payroll_date_from', '=', False), ('concept_id.payroll_date_from', '<=', payroll.date_end),
                '|', ('concept_id.payroll_date_to', '=', False), ('concept_id.payroll_date_to', '>=', payroll.date_end),
                '|', ('concept_id.is_recurring', '=', True), ('date_from', '>=', payroll.date_start),
            ])
            if applicable and not payroll.is_test:
                used = reservations.search([
                    ('assignment_id', 'in', applicable.ids), ('active', '=', True), ('exclusive', '=', True),
                    ('payroll_line_id.payroll_id', '!=', payroll.id or False),
                ]).assignment_id
                applicable -= assignments.browse(used.ids)
            by_contract = applicable.grouped('contract_id')
            for line in lines:
                concepts = by_contract.get(line.contract_id, assignments)
                output[line] = [
                    assignment.concept_id._velatek_snapshot(assignment, line)
                    for assignment in concepts.sorted(lambda item: (item.concept_id.payroll_sequence, item.id))
                ]
        return output

    def _velatek_check_earning_sources(self, entries, allocations):
        self.ensure_one()
        categories = {'bonus': 'bonus_amount', 'commission': 'commission_amount'}
        incidents = [allocation.incident_id for allocation in allocations
                     if allocation.allocated_amount and allocation.incident_id.incident_type in categories]
        seen = set()
        for entry in entries:
            category = entry['category']
            if entry['kind'] != 'earning' or not entry['amount'] or category not in categories:
                continue
            reference = ' '.join((entry['reference'] or '').casefold().split())
            key = (entry['concept'], reference)
            if key in seen:
                raise ValidationError(_('Hay dos aplicaciones de %s con la misma referencia de autorización.', entry['name']))
            seen.add(key)
            for incident in incidents:
                if incident.incident_type != category:
                    continue
                existing = ' '.join((incident.authorization_reference or '').casefold().split())
                if (existing and existing == reference) or not existing:
                    raise ValidationError(_(
                        '%(employee)s: revise %(concept)s. Hay una incidencia y un concepto del catálogo con la misma referencia o con una referencia faltante.',
                        employee=self.employee_id.display_name, concept=entry['name'],
                    ))
            if not self.prepayroll_line_id and self[categories[category]]:
                raise ValidationError(_(
                    '%(employee)s: use la columna manual o el catálogo para %(concept)s dentro de la misma planilla.',
                    employee=self.employee_id.display_name, concept=entry['name'],
                ))

    def _velatek_check_concept_snapshots(self):
        expected = self._velatek_get_concept_snapshots()
        for line in self:
            if (line.concept_snapshot or []) != expected.get(line, []):
                raise ValidationError(_('Los conceptos autorizados cambiaron. Recalcule la planilla antes de aprobarla.'))

    def _calculate_isr_salvador(self, taxable_base, frequency, ref_date=None, company=None):
        if taxable_base <= 0:
            return 0.0
        ref_date = ref_date or fields.Date.today()
        company = company or self.env.company
        tax_amount, _, _, _ = self.env['hr.sv.isr.table'].calculate_period_isr(taxable_base, ref_date, company, frequency)
        return tax_amount

    @api.depends('bonus_amount', 'payroll_id.payroll_type', 'payroll_id.date_end',
                 'payroll_id.aguinaldo_payment_date', 'payroll_id.currency_id', 'isr_taxable_base',
                 'income_tax_amount', 'aguinaldo_isr_reference', 'aguinaldo_isr_verified_amount')
    def _compute_aguinaldo_breakdown(self):
        for line in self:
            payroll = line.payroll_id
            bonus = max(0, line.bonus_amount) if payroll.payroll_type == 'bonus' else 0
            payment_date = payroll.aguinaldo_payment_date or payroll.date_end
            exempt = min(bonus, payroll._aguinaldo_exemption_limit(payment_date)) if payroll else 0
            line.aguinaldo_exempt_amount = exempt
            line.aguinaldo_taxable_amount = bonus - exempt
            line.aguinaldo_isr_review_needed = bool(
                exempt and line.isr_taxable_base > 0 and not line.income_tax_amount
                and not ((line.aguinaldo_isr_reference or '').strip()
                         and 0 <= line.aguinaldo_isr_verified_amount <= line.isr_taxable_base)
            )

    @api.depends(
        'remuneration_mode', 'period_wage', 'production_amount', 'viaticos_amount',
        'overtime_amount', 'night_overtime_amount', 'night_work_amount', 'holiday_work_amount', 'holiday_amount',
        'vacation_amount', 'weekly_rest_work_amount', 'bonus_amount', 'commission_amount',
        'other_income', 'other_withholdings_amount', 'absence_amount', 'deduction_amount',
        'loan_deduction_amount', 'salary_advance_amount', 'sick_ordinary_amount', 'sick_employer_amount',
        'outside_payment_amount', 'aguinaldo_isr_reference', 'aguinaldo_isr_verified_amount',
        'isr_recalc_reference', 'isr_recalc_withholding',
        'payroll_id.aguinaldo_payment_date', 'payroll_id.date_start', 'payroll_id.date_end',
        'payroll_id.company_id', 'payroll_id.payment_frequency', 'payroll_id.payroll_type', 'contract_id', 'prepayroll_line_id',
    )
    def _compute_preliminary_totals(self):
        # Optimizar búsquedas en batch
        prepayroll_line_ids = self.mapped('prepayroll_line_id').ids
        allocations_by_pline = {}
        if prepayroll_line_ids:
            all_allocs = self.env['hr.prepayroll.incident.allocation'].search([
                ('prepayroll_line_id', 'in', prepayroll_line_ids)
            ])
            for alloc in all_allocs:
                allocations_by_pline.setdefault(alloc.prepayroll_line_id.id, []).append(alloc)

        mutable = self.filtered(lambda line: not line.id or line.payroll_id.state not in ('validated', 'closed'))
        for line in self - mutable:
            line.concept_snapshot = line.concept_snapshot or []
            line.formula_snapshot = line.formula_snapshot or {'legacy': True}
            line.isss_employer_amount = line.isss_employer_amount or 0.0
            line.afp_employer_amount = line.afp_employer_amount or 0.0
            line.concept_employer_amount = line.concept_employer_amount or 0.0
        concepts = mutable._velatek_get_concept_snapshots()
        for line in mutable:
            entries = concepts.get(line, [])
            line._velatek_check_earning_sources(entries, allocations_by_pline.get(line.prepayroll_line_id.id, []))
            line.concept_snapshot = entries
            line.concept_employer_amount = sum(item['amount'] for item in entries if item['kind'] == 'contribution')
            base_part = 0.0 if line.remuneration_mode == 'production' else (line.period_wage or 0.0)
            # Imported holiday_amount mirrors holiday_work_amount for display.
            native_holiday = 0.0 if line.prepayroll_line_id else line.holiday_amount
            earnings = (
                base_part - line.sick_ordinary_amount + line.sick_employer_amount +
                (line.production_amount or 0.0) +
                (line.viaticos_amount or 0.0) +
                (line.overtime_amount or 0.0) +
                (line.night_overtime_amount or 0.0) +
                (line.night_work_amount or 0.0) +
                (line.holiday_work_amount or 0.0) +
                native_holiday +
                (line.vacation_amount or 0.0) +
                (line.weekly_rest_work_amount or 0.0) +
                (line.bonus_amount or 0.0) +
                (line.commission_amount or 0.0) +
                (line.other_income or 0.0) +
                sum(item['amount'] for item in entries if item['kind'] == 'earning')
            )

            # --- CÁLCULO DE BASES LEGALES ---
            native_base = max(0.0, (
                base_part - line.sick_ordinary_amount +
                (line.production_amount or 0.0) +
                native_holiday +
                (line.vacation_amount or 0.0) -
                (line.absence_amount or 0.0)
            ))

            isss_incident_base = 0.0
            afp_incident_base = 0.0
            isr_incident_base = 0.0

            if line.prepayroll_line_id:
                allocs = allocations_by_pline.get(line.prepayroll_line_id.id, [])
                for alloc in allocs:
                    incident = alloc.incident_id
                    if incident.incident_type == 'sick_leave':
                        employer_amount = alloc.allocated_days * incident.sick_employer_daily
                        if incident.sick_employer_affects_isss:
                            isss_incident_base += employer_amount
                        if incident.sick_employer_affects_afp:
                            afp_incident_base += employer_amount
                        if incident.sick_employer_affects_isr:
                            isr_incident_base += employer_amount
                        continue
                    if incident.incident_type not in INCIDENT_EARNINGS_TYPES:
                        continue
                    
                    # Utilizar snapshots si es un viático clasificado o si tiene snapshot seteado recientemente
                    if incident.contribution_snapshot_set or incident.incident_type == 'viaticos' and incident.viatic_treatment:
                        if incident.affects_isss_snapshot:
                            isss_incident_base += alloc.allocated_amount
                        if incident.affects_afp_snapshot:
                            afp_incident_base += alloc.allocated_amount
                        if incident.affects_isr_snapshot:
                            isr_incident_base += alloc.allocated_amount
                    else:
                        # Fallback a concepto o default para incidencias antiguas u otros tipos
                        concept = incident.concept_id
                        if concept:
                            if concept.affects_isss:
                                isss_incident_base += alloc.allocated_amount
                            if concept.affects_afp:
                                afp_incident_base += alloc.allocated_amount
                            if concept.affects_isr:
                                isr_incident_base += alloc.allocated_amount
                        else:
                            isss_incident_base += alloc.allocated_amount
                            afp_incident_base += alloc.allocated_amount
                            isr_incident_base += alloc.allocated_amount
            else:
                # Líneas manuales: asumimos todo excepto viáticos como base
                manual_incident_total = (
                    (line.overtime_amount or 0.0) +
                    (line.night_overtime_amount or 0.0) +
                    (line.night_work_amount or 0.0) +
                    (line.holiday_work_amount or 0.0) +
                    (line.weekly_rest_work_amount or 0.0) +
                    (line.bonus_amount or 0.0) +
                    (line.commission_amount or 0.0) +
                    (line.other_income or 0.0)
                )
                isss_incident_base = manual_incident_total
                afp_incident_base = manual_incident_total
                isr_incident_base = manual_incident_total

            isss_incident_base += sum(item['amount'] for item in entries if item['isss'])
            afp_incident_base += sum(item['amount'] for item in entries if item['afp'])
            isr_incident_base += sum(item['amount'] for item in entries if item['isr'])

            line.isss_taxable_base = line.currency_id.round(native_base + isss_incident_base) if line.currency_id else (native_base + isss_incident_base)
            line.afp_taxable_base = line.currency_id.round(native_base + afp_incident_base) if line.currency_id else (native_base + afp_incident_base)
            line.isr_taxable_base = line.currency_id.round(native_base + isr_incident_base) if line.currency_id else (native_base + isr_incident_base)

            payroll = line.payroll_id
            aguinaldo_date = payroll.aguinaldo_payment_date or payroll.date_end
            bonus = max(0, line.bonus_amount) if payroll.payroll_type == 'bonus' else 0
            exempt = min(bonus, payroll._aguinaldo_exemption_limit(aguinaldo_date)) if payroll else 0
            if exempt:
                line.isr_taxable_base = max(0, line.isr_taxable_base - exempt)

            q25 = line.payroll_id.payroll_type == 'q25'
            if q25:
                line.isss_taxable_base = line.afp_taxable_base = line.isr_taxable_base = 0.0
            line.total_earned = earnings

            ref_date = (line.payroll_id and (line.payroll_id.date_end or line.payroll_id.date_start)) or fields.Date.today()
            company = (line.payroll_id and line.payroll_id.company_id) or line.company_id or self.env.company
            freq = (line.payroll_id and line.payroll_id.payment_frequency) or 'monthly'

            isss_subject = afp_subject = 0.0
            line.isss_employer_amount = line.afp_employer_amount = 0.0
            # ISSS
            if line.payroll_id and line.payroll_id.payroll_type in ('professional_services', 'bonus', 'q25'):
                line.isss_parameter_id = False
                line.isss_rate_snapshot = 0.0
                line.isss_employer_rate_snapshot = 0.0
                line.isss_employee_amount = 0.0
            else:
                isss_param = self.env['hr.sv.social.security.parameter'].get_active_parameter(ref_date, company)
                isss_calc, isss_empr, isss_subject = isss_param.calculate_isss(line.isss_taxable_base, freq, currency=company.currency_id)
                line.isss_parameter_id = isss_param
                line.isss_rate_snapshot = isss_param.employee_rate
                line.isss_employer_rate_snapshot = isss_param.employer_rate
                line.isss_employee_amount = isss_calc
                line.isss_employer_amount = isss_empr

            # AFP
            if line.payroll_id and line.payroll_id.payroll_type in ('professional_services', 'bonus', 'q25'):
                line.afp_parameter_id = False
                line.afp_rate_snapshot = 0.0
                line.afp_employer_rate_snapshot = 0.0
                line.afp_employee_amount = 0.0
            else:
                afp_id = line.employee_id.velatek_afp_id
                afp_param = self.env['hr.sv.pension.parameter'].get_active_parameter(ref_date, company, afp_id=afp_id)
                afp_calc, afp_empr, afp_subject = afp_param.calculate_afp(line.afp_taxable_base, freq, ref_date=ref_date, currency=company.currency_id)
                line.afp_parameter_id = afp_param
                line.afp_rate_snapshot = afp_param.employee_rate
                line.afp_employer_rate_snapshot = afp_param.employer_rate
                line.afp_employee_amount = afp_calc
                line.afp_employer_amount = afp_empr

            # ISR
            isr_period_factor = 1.0
            taxable_base_isr = max(0.0, line.isr_taxable_base - (line.isss_employee_amount or 0.0) - (line.afp_employee_amount or 0.0))
            if q25:
                line.isr_table_id = line.isr_bracket_id = False
                line.income_tax_amount = line.isr_rate_snapshot = 0.0
                line.isr_fixed_fee_snapshot = line.isr_excess_over_snapshot = 0.0
            elif line.payroll_id and line.payroll_id.payroll_type == 'professional_services':
                line.isr_table_id = False
                line.isr_bracket_id = False
                rate = line.contract_id._honorarium_tax_rate() if line.contract_id else 0.0
                line.income_tax_amount = line.currency_id.round(taxable_base_isr * rate / 100.0)
                line.isr_rate_snapshot = rate
                line.isr_fixed_fee_snapshot = 0.0
                line.isr_excess_over_snapshot = 0.0
            elif exempt and not taxable_base_isr:
                line.isr_table_id = line.isr_bracket_id = False
                line.income_tax_amount = line.isr_rate_snapshot = 0
                line.isr_fixed_fee_snapshot = line.isr_excess_over_snapshot = 0
            else:
                isr_date = aguinaldo_date if exempt else ref_date
                period_days = (payroll.date_end - payroll.date_start).days + 1 if payroll.date_start and payroll.date_end else None
                isr_calc, isr_bracket, isr_table, isr_period_factor = self.env['hr.sv.isr.table'].calculate_period_isr(
                    taxable_base_isr, isr_date, company, 'monthly' if exempt else freq, period_days=period_days,
                )
                if exempt and not isr_calc:
                    if ((line.aguinaldo_isr_reference or '').strip()
                            and 0 <= line.aguinaldo_isr_verified_amount <= taxable_base_isr):
                        isr_calc = line.aguinaldo_isr_verified_amount
                line.isr_table_id = isr_table
                line.isr_bracket_id = isr_bracket
                line.income_tax_amount = isr_calc
                if isr_bracket:
                    line.isr_rate_snapshot = isr_bracket.rate
                    line.isr_fixed_fee_snapshot = isr_bracket.fixed_fee
                    line.isr_excess_over_snapshot = isr_bracket.excess_over
                else:
                    line.isr_rate_snapshot = 0.0
                    line.isr_fixed_fee_snapshot = 0.0
                    line.isr_excess_over_snapshot = 0.0

            if (line.isr_recalc_reference and payroll.payroll_type == 'regular'
                    and not payroll.is_test and payroll.date_end and self.env['hr.sv.legal.policy']._isr_recalculation_month(
                        payroll.date_end, payroll.company_id)):
                line.income_tax_amount = line.currency_id.round(line.isr_recalc_withholding)

            deductions = (
                (line.isss_employee_amount or 0.0) +
                (line.afp_employee_amount or 0.0) +
                (line.income_tax_amount or 0.0) +
                (line.other_withholdings_amount or 0.0) +
                (line.absence_amount or 0.0) +
                (line.deduction_amount or 0.0) +
                (line.loan_deduction_amount or 0.0) +
                sum(item['amount'] for item in entries if item['kind'] == 'deduction')
            )
            earnings = company.currency_id.round(earnings)
            deductions = company.currency_id.round(deductions)
            payment = company.currency_id.round(earnings - deductions)
            outside = line.outside_payment_amount or 0.0

            line.total_earned = earnings
            line.total_deductions = deductions
            line.net_before_advance = payment
            line.payment_amount = company.currency_id.round(payment - line.salary_advance_amount)
            line.total_to_settle = company.currency_id.round(line.payment_amount + outside)
            line.formula_snapshot = {
                'engine_version': 2, 'reference_date': ref_date.isoformat(),
                'currency': company.currency_id.name, 'currency_rounding': company.currency_id.rounding,
                'period_salary': base_part, 'payable_days': line.days_to_pay,
                'attendance_hours': line.prepayroll_line_id.worked_hours_snapshot,
                'isss_parameter': line.isss_parameter_id.id or False,
                'afp_parameter': line.afp_parameter_id.id or False,
                'isr_table': line.isr_table_id.id or False, 'isr_bracket': line.isr_bracket_id.id or False,
                'isss_base': line.isss_taxable_base, 'isss_subject_base': isss_subject,
                'isss_employee_rate': line.isss_rate_snapshot, 'isss_employer_rate': line.isss_employer_rate_snapshot,
                'afp_base': line.afp_taxable_base, 'afp_subject_base': afp_subject,
                'afp_employee_rate': line.afp_rate_snapshot, 'afp_employer_rate': line.afp_employer_rate_snapshot,
                'isr_base_before_legal_deductions': line.isr_taxable_base, 'isr_subject_base': taxable_base_isr,
                'isr_rate': line.isr_rate_snapshot, 'isr_fixed_fee': line.isr_fixed_fee_snapshot,
                'isr_excess_over': line.isr_excess_over_snapshot,
                'isr_period_factor': isr_period_factor, 'isr_equivalent_base': taxable_base_isr / isr_period_factor, 'isr_recalc_reference': line.isr_recalc_reference,
                'incidents': [{'id': allocation.incident_id.id, 'amount': allocation.allocated_amount,
                               'days': allocation.allocated_days, 'hours': allocation.allocated_hours}
                              for allocation in allocations_by_pline.get(line.prepayroll_line_id.id, [])],
                'earnings': earnings, 'deductions': deductions, 'net_before_advance': payment,
                'advance': line.salary_advance_amount, 'total_to_settle': line.total_to_settle,
            }

    _sql_constraints = [
        ('unique_payroll_employee_contract', 'unique(payroll_id, employee_id, contract_id)', 'El empleado ya tiene una línea con el mismo contrato en esta planilla.')
    ]
