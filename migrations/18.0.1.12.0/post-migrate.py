from odoo import SUPERUSER_ID


def migrate(cr, version):
    # Preserve the existing departure date when the employee is reactivated.
    cr.execute("""
        INSERT INTO hr_employee_velatek_movement
            (employee_id, company_id, movement_date, kind, departure_reason_id,
             user_id, create_uid, write_uid, create_date, write_date)
        SELECT employee.id, employee.company_id, employee.departure_date, 'departure', employee.departure_reason_id,
               %s, %s, %s, now(), now()
          FROM hr_employee employee
         WHERE employee.active IS FALSE AND employee.departure_date IS NOT NULL
           AND NOT EXISTS (
               SELECT 1 FROM hr_employee_velatek_movement event
                WHERE event.employee_id = employee.id AND event.kind = 'departure'
           )
    """, (SUPERUSER_ID, SUPERUSER_ID, SUPERUSER_ID))
