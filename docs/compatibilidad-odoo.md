# Instalación de RRHH Velatek SV en Odoo 18 y 19

Añada al `addons_path` el directorio que contiene `rrhh_velatek_sv`. Ambas versiones usan el mismo módulo de Aplicaciones. Instale `xlsxwriter` en el entorno Python de Odoo.

- **Odoo 18.** Instale primero **Contratos de empleados** (`hr_contract`), la aplicación estándar de Odoo 18. Use **Empleados → Contratos** para gestionar la referencia de planilla y sus cambios de salario o jornada.
- **Odoo 19.** Use **Empleados → Contratos para planilla SV**. El administrador de RRHH marca una versión por contrato como referencia de planilla. El sistema usa las vigencias nativas del empleado para leer el salario y la jornada.

La compatibilidad abarca la instalación del módulo en ambas versiones. La actualización de una base de 18 a 19 requiere migrar y verificar las referencias de contratos asociadas a documentos, incidencias, planillas y saldos históricos.
