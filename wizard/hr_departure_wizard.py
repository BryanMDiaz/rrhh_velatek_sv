from odoo import models

from ..models.contracts.hr_contract_workflow import WORKFLOW_TOKEN


class HrDepartureWizard(models.TransientModel):
    _inherit = 'hr.departure.wizard'

    def action_register_departure(self):
        self.ensure_one()
        employee = self.employee_id
        employee.check_access('write')
        if self.set_date_end and employee.contract_id:
            employee.contract_id._velatek_require_contract_manager()
            wizard = self.with_context(velatek_contract_workflow=WORKFLOW_TOKEN)
        else:
            wizard = self
        result = super(HrDepartureWizard, wizard).action_register_departure()
        if not employee.active:
            last_departure = employee.velatek_movement_ids.filtered(lambda event: event.kind == 'departure').sorted('id', reverse=True)[:1]
            if last_departure:
                last_departure.sudo().write({
                    'movement_date': self.departure_date,
                    'departure_reason_id': self.departure_reason_id.id,
                })
        return result
