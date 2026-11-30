from copy import deepcopy
from io import BytesIO

from lxml import etree

from odoo import api, models
from odoo.tools import file_open
from odoo.tools.convert import convert_xml_import

from ..compatibility import ODOO_19


MODULE = 'rrhh_velatek_sv'


class IrModelData(models.Model):
    _inherit = 'ir.model.data'

    @api.model
    def _velatek_load_operational_groups(self):
        self._velatek_import_data('security/operational_groups.xml', _adapt_operational_groups)

    @api.model
    def _velatek_load_compatible_views(self):
        for filename in (
            'hr_contract_template_views.xml',
            'hr_employee_views.xml',
            'hr_contract_views.xml',
            'hr_prepayroll_views.xml',
            'hr_employee_production_views.xml',
            'hr_employee_incident_views.xml',
            'hr_payroll_views.xml',
            'hr_employee_loan_views.xml',
        ):
            self._velatek_import_data('views/' + filename, _adapt_views)

    def _velatek_import_data(self, filename, adapt):
        module = self.env['ir.module.module'].search([('name', '=', MODULE)], limit=1)
        mode = 'init' if module.state == 'to install' else 'update'
        with file_open(f'{MODULE}/{filename}', 'rb') as source:
            if not ODOO_19:
                convert_xml_import(self.env, MODULE, source, mode=mode)
                return
            tree = etree.parse(source)
        adapt(tree)
        source = BytesIO(etree.tostring(tree, encoding='utf-8'))
        source.name = filename
        convert_xml_import(self.env, MODULE, source, mode=mode)


def _adapt_operational_groups(tree):
    root = tree.getroot()
    root.insert(0, etree.XML('''
        <record id="privilege_velatek_hr_operations" model="res.groups.privilege">
            <field name="name">Operaciones de RRHH El Salvador</field>
            <field name="category_id" ref="base.module_category_human_resources"/>
        </record>
    '''))
    field = root.find("./record[@id='group_hr_responsible']/field[@name='category_id']")
    field.attrib.update({'name': 'privilege_id', 'ref': 'privilege_velatek_hr_operations'})


def _adapt_views(tree):
    for group in tree.xpath('//search//group[@expand]'):
        group.attrib.pop('expand', None)
        group.attrib.pop('string', None)
    for field in tree.xpath('//field[@domain]'):
        field.set('domain', field.get('domain').replace('contract_ids.state', 'version_ids.state')
                  .replace('contract_ids.velatek_remuneration_mode', 'version_ids.velatek_remuneration_mode'))
    for field in tree.xpath("//field[@name='gender' or @name='bank_account_id']"):
        field.set('name', {'gender': 'sex', 'bank_account_id': 'bank_account_ids'}[field.get('name')])
    for group in tree.xpath("//group[@invisible='not contract_id']"):
        group.set('invisible', 'not version_id')
        group.find("field[@name='contract_id']").set('name', 'version_id')
    for domain in tree.xpath("//field[@name='domain']"):
        if domain.text == "[('contract_id', '!=', False)]":
            domain.text = "[('contract_date_start', '!=', False)]"
    for menu in tree.xpath("//menuitem[@parent='hr_contract.menu_human_resources_configuration_contract']"):
        menu.set('parent', 'hr.menu_human_resources_configuration')
        menu.set('groups', 'hr.group_hr_manager')
    if tree.find(".//record[@id='hr_contract_view_form_velatek']") is not None:
        _adapt_contract_views(tree)


def _adapt_contract_views(tree):
    form_record = tree.find(".//record[@id='hr_contract_view_form_velatek']")
    list_record = tree.find(".//record[@id='hr_contract_view_tree_velatek']")
    form = etree.XML('''
        <form>
            <header><field name="state" widget="statusbar" options="{'clickable': True}"/></header>
            <sheet>
                <div name="button_box"/>
                <group>
                    <group>
                        <field name="name"/>
                        <field name="employee_id" required="1"/>
                        <field name="company_id"/>
                        <field name="contract_type_id"/>
                        <field name="job_id"/>
                        <field name="department_id"/>
                    </group>
                    <group>
                        <field name="date_version"/>
                        <field name="contract_date_start"/>
                        <field name="contract_date_end"/>
                        <field name="resource_calendar_id"/>
                        <field name="currency_id" invisible="1"/>
                        <field name="wage" invisible="velatek_remuneration_mode == 'production'"/>
                    </group>
                </group>
                <notebook><page string="Condiciones de planilla"><group/></page></notebook>
            </sheet>
        </form>
    ''')
    shared_arch = form_record.find("field[@name='arch']")
    for destination, expression in (
        ('./header', '//header'),
        ('./sheet/div', "//div[@name='button_box']"),
        ('./sheet/notebook/page/group', "//group[@name='salary_info']"),
        ('./sheet/notebook', '//notebook'),
    ):
        target = form.find(destination)
        fragment = next(node for node in shared_arch if node.get('expr') == expression)
        target.extend(deepcopy(child) for child in fragment)
    columns = etree.XML('''
        <list>
            <field name="employee_id"/>
            <field name="contract_date_start"/>
            <field name="contract_date_end"/>
            <field name="contract_type_id"/>
            <field name="state"/>
            <field name="company_id" groups="base.group_multi_company"/>
        </list>
    ''')
    columns.insert(4, deepcopy(list_record.find("field[@name='arch']/xpath/field")))
    for record, arch in ((form_record, form), (list_record, columns)):
        record.find("field[@name='model']").text = 'hr.version'
        record.remove(record.find("field[@name='inherit_id']"))
        field = record.find("field[@name='arch']")
        field[:] = [arch]
    menu = tree.find(".//menuitem[@id='menu_hr_contract_velatek']")
    menu.addprevious(etree.XML('''
        <record id="action_hr_contract_velatek" model="ir.actions.act_window">
            <field name="name">Contratos para planilla SV</field>
            <field name="res_model">hr.version</field>
            <field name="view_mode">list,form</field>
            <field name="view_id" ref="hr_contract_view_tree_velatek"/>
            <field name="domain">[('employee_id', '!=', False)]</field>
        </record>
    '''))
    menu.addprevious(etree.XML('''
        <record id="action_hr_contract_velatek_form" model="ir.actions.act_window.view">
            <field name="sequence">20</field>
            <field name="view_mode">form</field>
            <field name="view_id" ref="hr_contract_view_form_velatek"/>
            <field name="act_window_id" ref="action_hr_contract_velatek"/>
        </record>
    '''))
    menu.attrib.update({
        'name': 'Contratos para planilla SV',
        'action': 'action_hr_contract_velatek',
        'groups': 'hr.group_hr_manager',
    })
