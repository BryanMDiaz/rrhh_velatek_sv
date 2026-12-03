from odoo import api, models
from odoo.exceptions import AccessError, ValidationError


def check_allowed_company(records, company_id):
    if company_id and not records.env.su and company_id not in records.env.companies.ids:
        raise AccessError(records.env._('La compañía debe estar habilitada en esta sesión.'))


class CompanyScope(models.AbstractModel):
    _name = 'rrhh.velatek.company.scope'
    _description = 'Control de compañía de RRHH Velatek'
    _check_company_auto = True
    _velatek_company_dependencies = ()

    @api.model_create_multi
    def create(self, vals_list):
        company_field = self._fields['company_id']
        if company_field.related:
            # The owning record determines the company, including in imports.
            vals_list = [{key: value for key, value in vals.items() if key != 'company_id'} for vals in vals_list]
        else:
            default_company_id = self.default_get(['company_id']).get('company_id')
            for vals in vals_list:
                check_allowed_company(self, vals.get('company_id', default_company_id))
        records = self
        if company_field.related and 'default_company_id' in self.env.context:
            context = dict(self.env.context)
            context.pop('default_company_id')
            records = self.with_context(context)
        return super(CompanyScope, records).create(vals_list).with_env(self.env)

    def write(self, vals):
        company_field = self._fields['company_id']
        if company_field.related and 'company_id' in vals:
            vals = dict(vals)
            vals.pop('company_id')
        elif 'company_id' in vals:
            check_company_transfer(self, vals['company_id'], self._velatek_company_dependencies)
        result = super().write(vals)
        if company_field.related and company_field.related.split('.')[0] in vals:
            self.check_access('write')
        return result


def check_company_transfer(records, company_id, dependencies):
    """Keep historic operations attached to their original company."""
    check_allowed_company(records, company_id)
    if not dependencies:
        return
    records.check_access('write')
    moving = records.filtered(lambda record: record.company_id.id != company_id)
    if not moving:
        return
    for model, field in dependencies:
        if records.env[model].sudo().with_context(active_test=False).search_count([(field, 'in', moving.ids)], limit=1):
            raise ValidationError(records.env._(
                'No se puede cambiar la compañía mientras existan operaciones de RRHH vinculadas.'
            ))
