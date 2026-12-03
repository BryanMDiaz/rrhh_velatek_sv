from odoo import models, fields, api, _
from odoo.exceptions import ValidationError
from ..company_scope import check_allowed_company
from ..operational_security import MANAGER, require_group
from .payroll_parameter_utils import check_effective_periods, find_effective_parameter

class HrSvIsrTable(models.Model):
    _name = 'hr.sv.isr.table'
    _inherit = ['rrhh.velatek.company.scope', 'hr.sv.legal.version']
    _check_company_auto = True
    _description = 'Tabla de Retención ISR'
    _order = 'date_from desc, id desc'

    name = fields.Char(string='Nombre', required=True, tracking=True)
    code = fields.Char(string='Código', default='isr_table', required=True, tracking=True)
    payment_frequency = fields.Selection([
        ('monthly', 'Mensual'),
        ('biweekly', 'Quincenal'),
        ('weekly', 'Semanal'),
        ('fourteen_days', 'Catorcenal'),
        ('other', 'Otro'),
        ('recalc_first', 'Primer recálculo'),
        ('recalc_second', 'Segundo recálculo')
    ], string='Frecuencia de Pago', required=True)
    
    date_from = fields.Date(string='Vigencia Desde', required=True, index=True, tracking=True)
    date_to = fields.Date(string='Vigencia Hasta', index=True, tracking=True)
    
    company_id = fields.Many2one('res.company', string='Compañía', default=lambda self: self.env.company, required=False, index=True)
    active = fields.Boolean(string='Activo', default=True)
    legal_reference = fields.Char(string='Referencia Legal', tracking=True)
    notes = fields.Text(string='Notas')
    
    bracket_ids = fields.One2many('hr.sv.isr.bracket', 'table_id', string='Tramos ISR', copy=True)

    def _legal_scope_fields(self):
        return ('payment_frequency', 'company_id')

    def _check_legal_payload(self):
        super()._check_legal_payload()
        bands = self.bracket_ids.sorted('sequence')
        if not bands or bands[0].from_amount != 0 or bands[-1].to_amount:
            raise ValidationError(_('La tabla debe empezar en cero y terminar con un tramo sin tope.'))
        for index, band in enumerate(bands):
            previous = bands[index - 1] if index else None
            if (not 0 <= band.rate <= 100 or min(band.from_amount, band.fixed_fee, band.excess_over) < 0
                    or (band.to_amount and band.to_amount < band.from_amount)
                    or (previous and (not previous.to_amount
                        or round(band.from_amount - previous.to_amount, 2) != 0.01))):
                raise ValidationError(_('Revise el orden, los límites y las tasas de los tramos.'))

    @api.constrains('date_from', 'date_to', 'payment_frequency', 'company_id', 'active')
    def _check_overlap(self):
        check_effective_periods(self, ('payment_frequency', 'company_id'))

    @api.model
    def get_active_table(self, date, company=None, payment_frequency='monthly'):
        date_val = fields.Date.to_date(date) if date else fields.Date.today()
        company_id = company.id if hasattr(company, 'id') and company else (company if isinstance(company, int) and company else self.env.company.id)
        check_allowed_company(self, company_id)
        
        base_domain = [
            ('payment_frequency', '=', payment_frequency),
            ('active', '=', True),
            ('date_from', '<=', date_val),
            '|', ('date_to', '=', False), ('date_to', '>=', date_val),
        ]

        if company_id:
            table = find_effective_parameter(self, base_domain + [('company_id', '=', company_id)])
            if table:
                return table

        table = find_effective_parameter(self, base_domain + [('company_id', '=', False)])
        if table:
            return table

        raise ValidationError(_("No hay tabla ISR vigente para la compañía, frecuencia %s y fecha %s. Configure la tabla antes de calcular la planilla.") % (payment_frequency, date_val))

    @api.model
    def calculate_period_isr(self, taxable_base, date, company, frequency, period_days=None):
        factor = 1.0
        if frequency in ('fourteen_days', 'other'):
            days = 14 if frequency == 'fourteen_days' else period_days
            if not days or days <= 0:
                raise ValidationError(_('Indique los días del período especial para calcular el ISR.'))
            factor = days / 30.0
            frequency = 'monthly'
        table = self.get_active_table(date, company, frequency)
        amount, bracket = table.calculate_isr(
            taxable_base / factor, currency=company.currency_id, period_factor=factor,
        )
        return amount, bracket, table, factor

    def calculate_isr(self, taxable_base, currency=None, period_factor=1.0):
        self.ensure_one()
        sorted_brackets = self.bracket_ids.sorted(key=lambda b: (b.sequence, b.from_amount))
        if not sorted_brackets:
            raise ValidationError(_('La tabla ISR %s no tiene tramos. Configure los tramos antes de calcular la planilla.') % self.name)
        if taxable_base <= 0:
            return 0.0, False

        currency = currency or self.company_id.currency_id or self.env.company.currency_id
        matched_bracket = False
        for bracket in sorted_brackets:
            lower_bound_ok = currency.compare_amounts(taxable_base, bracket.from_amount) >= 0
            upper_bound_ok = not bracket.to_amount or currency.compare_amounts(taxable_base, bracket.to_amount) <= 0
            
            if lower_bound_ok and upper_bound_ok:
                matched_bracket = bracket
                break

        if not matched_bracket:
            raise ValidationError(_("La base imponible (%s) no se encuentra dentro de ningún tramo de la tabla ISR '%s'.", taxable_base, self.name))

        excess = taxable_base - matched_bracket.excess_over
        tax = matched_bracket.fixed_fee + (excess * (matched_bracket.rate / 100.0))
        return currency.round(tax * period_factor), matched_bracket


class HrSvIsrBracket(models.Model):
    _name = 'hr.sv.isr.bracket'
    _inherit = ['rrhh.velatek.company.scope']
    _check_company_auto = True
    _description = 'Tramo de Tabla ISR'
    _order = 'sequence, from_amount'

    table_id = fields.Many2one('hr.sv.isr.table', string='Tabla ISR', required=True, ondelete='cascade', check_company=True, index=True)
    company_id = fields.Many2one(related='table_id.company_id', store=True, index=True)
    sequence = fields.Integer(string='Secuencia', default=10)
    name = fields.Char(string='Descripción / Tramo')
    
    from_amount = fields.Float(string='Desde ($)', required=True)
    to_amount = fields.Float(string='Hasta ($)', help="0.0 para tramo sin límite superior")
    excess_over = fields.Float(string='Sobre el Exceso de ($)', required=True)
    fixed_fee = fields.Float(string='Cuota Fija ($)', default=0.0)
    rate = fields.Float(string='Porcentaje Exceso (%)', required=True)


    def _check_legal_parent_editable(self, tables):
        if not self.env.su:
            require_group(self, MANAGER)
            tables.check_access('write')
            tables._lock_legal_catalog()
            tables.invalidate_recordset()
            if tables.filtered('active'):
                raise ValidationError(_('Edite los tramos en una versión en borrador.'))

    @api.model_create_multi
    def create(self, vals_list):
        default_id = self.default_get(['table_id']).get('table_id')
        self._check_legal_parent_editable(self.env['hr.sv.isr.table'].browse(
            sorted({vals.get('table_id', default_id) for vals in vals_list} - {None, False})
        ))
        return super().create(vals_list)

    def write(self, vals):
        self._check_legal_parent_editable(self.table_id | self.env['hr.sv.isr.table'].browse(vals.get('table_id')))
        return super().write(vals)

    @api.ondelete(at_uninstall=False)
    def _unlink_unless_legal_draft(self):
        self._check_legal_parent_editable(self.table_id)
