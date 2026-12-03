# RRHH Velatek SV

Módulo para Odoo 18.0 que gestiona expedientes de empleados, contratos y planilla de El Salvador.

## Funcionalidades

- Expediente de empleados con identificación, AFP, beneficiarios, documentos y datos bancarios.
- Contratos nativos con cambios de salario y jornada por vigencia, plantillas y generación de documentos.
- Incidencias, conciliación con asistencias y registro de producción por proyecto.
- Preplanilla y planilla local, parámetros de salario mínimo, ISSS, pensiones e ISR, boletas PDF y exportación XLSX.
- Préstamos y anticipos con cuotas, aplicación en planilla y documentos imprimibles.
- Vacaciones, prestaciones, liquidaciones y lotes Q25.
- Exportaciones fiscales y registro de pagos con referencia a transacciones bancarias.

## Dependencias

El manifiesto declara `hr`, `hr_contract`, `hr_attendance`, `hr_maintenance`, `analytic`, `project`, `account`, `mail`, `resource` y `web`. Odoo instala las dependencias automáticamente. El entorno Python requiere `python-dateutil`, `lxml`, `MarkupSafe`, `pytz` y `XlsxWriter`. La impresión PDF usa el motor de reportes de Odoo y requiere `wkhtmltopdf` para producir PDF.

La planilla local se guarda en `hr.prepayroll` y `hr.payroll` con sus respectivas líneas. Su instalación es independiente de la aplicación Enterprise de nómina, que opera sobre `hr.payslip`.

## Arquitectura

| Ruta | Responsabilidad |
| --- | --- |
| `models/employee`, `models/contracts` | Extensiones de empleados y contratos nativos, expedientes y vigencias contractuales. |
| `models/payroll`, `models/attendance` | Cálculo de preplanilla y planilla, parámetros, producción, incidencias y asistencias. |
| `models/loans`, `models/benefits`, `models/accounting` | Préstamos y anticipos, prestaciones y registro contable/fiscal. |
| `controllers`, `report`, `wizard` | Descargas HTTP, reportes PDF/XLSX y asistentes. |
| `security`, `data`, `views`, `static/src` | Permisos, datos iniciales, vistas estándar y componentes OWL. |
| `migrations`, `tests`, `docs` | Actualizaciones versionadas, pruebas y documentación funcional. |

Se conservan los nombres técnicos, las tablas, los IDs XML, las claves de los widgets y la ruta HTTP de descarga. Las extensiones de los modelos nativos y locales encadenan sus métodos mediante `super()`. Los componentes OWL están registrados por separado para las líneas de preplanilla y la hoja de planilla.

Una separación futura en addons puede empezar por las exportaciones y la integración contable, previa revisión de sus campos, permisos y acciones. Los préstamos y las prestaciones aún dependen de los estados y líneas de planilla. Conviene definir primero sus puntos de extensión y mantener la propiedad de los modelos e IDs durante la migración. La integración con `hr.payslip` requeriría un mapeo explícito de períodos, estados, conceptos y totales históricos.

## Instalación y actualización

Añada al `addons_path` el directorio que contiene este módulo y consulte el procedimiento de instalación limpia y actualización sobre una copia de la base. [Validación en Odoo 18](docs/compatibilidad-odoo.md)

## Multiempresa

Los registros operativos utilizan la compañía del registro principal. Los formularios que abren una operación nueva proponen la compañía activa. Los usuarios trabajan con las compañías habilitadas en la sesión y RRHH conserva sus permisos de acceso dentro de cada compañía. Los catálogos compartidos, como las tasas generales, las plantillas globales y los tipos de préstamo comunes, tienen compañía vacía.

Los códigos de empleado y las referencias de préstamo se numeran por compañía. La primera operación de cada tipo crea su secuencia local a partir de la configuración general. Los códigos y las referencias existentes se conservan. Las integraciones deben identificar empleados y préstamos por su ID o por compañía y código o referencia.

La base de datos impide repetir referencias de préstamo y números de cuota, duplicar una planilla ordinaria activa desde la misma preplanilla y superponer preplanillas oficiales o anticipos aprobados/entregados para el mismo ámbito. Una operación histórica vinculada conserva su compañía de origen. Si la migración detecta enlaces históricos incompatibles o datos que impiden agregar una restricción, la actualización requiere conciliar esos registros en una copia de la base. [Validación multiempresa](docs/compatibilidad-odoo.md#validación-multiempresa)

## Expediente y recontrataciones

Abra **Empleados → Datos de los empleados**. Las pestañas **Datos del empleado** e **Información laboral** reúnen la captura personal, bancaria, previsional y laboral. **Documentos y beneficiarios** agrupa el respaldo del expediente y los dependientes. **Contratos e historial** reúne contratos, salarios y movimientos. **Gestiones** muestra préstamos, prestaciones y equipos asignados en Mantenimiento. Para una planilla centralizada, use **Ubicación de trabajo** para distinguir sucursales dentro de la misma compañía.

Para registrar una salida, use **Archivar** y complete el asistente de salida con la fecha y el cierre del contrato. Para una recontratación, encuentre la ficha con el filtro **Archivado**, abra **Recontratar** y guarde el contrato nuevo con la fecha de ingreso que corresponda. La acción reactiva la misma ficha antes de abrir el formulario. El código, los contratos previos, los cambios salariales, los documentos y los movimientos quedan vinculados al empleado original.

La antigüedad se muestra en días acumulados de contratos vigentes o cerrados. Los intervalos superpuestos se cuentan una sola vez y los períodos sin contrato se omiten. Si la ficha todavía no tiene contratos, se usa la fecha de ingreso registrada. El historial de movimientos empieza con los cambios capturados por esta versión. La migración recupera la fecha de salida de los empleados archivados que ya la tenían registrada. Los datos bancarios, salariales y el respaldo de incapacidades se mantienen bajo permisos de RRHH.

## Contratos laborales

En **Empleados → Contratos**, los contratos nuevos siguen Borrador, En revisión, Aprobado, Firmado, Vigente y Finalizado. Aprobar, activar, finalizar y preparar renovaciones requiere el rol de responsable de contratos. Después de aprobar, genere el documento y registre su firma antes de activar. La renovación abre otro contrato vinculado al anterior. Los contratos existentes conservan su estado.

En **Cambios de salario y jornada**, registre el importe y el horario con fecha de vigencia. Un período que cruza la vigencia se prorratea por días. Las modificaciones que afectarían una planilla o preplanilla oficial validada o cerrada se rechazan. En las plantillas ya utilizadas, use **Nueva versión** para preparar los cambios.

El aviso de vencimiento usa la configuración nativa de días de anticipación por compañía y se asigna al responsable del contrato. [Validación contractual](docs/compatibilidad-odoo.md#validación-de-contratos)

## Preparación y simulación de preplanilla

En **Empleados → Operación mensual → Preplanillas**, seleccione compañía, fechas, frecuencia y tipo. Al guardar, la ficha carga los contratos elegibles. **Recalcular todo** vuelve a consultar las fuentes y la pestaña **Revisión** permite recalcular una línea o registrar una incidencia para aprobación.

La revisión muestra asistencia registrada, vacaciones ya pagadas por separado, advertencias, descuentos estimados de ISSS, AFP e ISR, y la diferencia por empleado frente a la última planilla oficial cerrada del mismo tipo y frecuencia. La asistencia es un dato de revisión. Los descuentos por ausencia y las horas extra se aplican mediante sus incidencias aprobadas. Las comisiones de ventas entran mediante la incidencia aprobada de tipo **Comisión**, donde se registra la referencia de autorización. Los pagos de vacaciones que ya se registraron como prestación se muestran aparte para evitar pagarlos dos veces.

Active **De prueba** al crear la preplanilla para simular el período. La generación oficial exige validar y cerrar la preplanilla. Una preplanilla de prueba solo genera una planilla de prueba y el flujo de simulación conserva los saldos de préstamos y las incidencias reales.

## Motor de cálculo y contabilización

En **Empleados → Configuración → Planillas → Conceptos salariales**, defina conceptos de ingreso, deducción o aportación patronal con sus bases legales, vigencias y cuentas. En **Operación mensual → Conceptos por empleado**, asocie un concepto a un contrato, tipo de planilla y período. Autorice la aplicación antes de calcular. La regla parametrizada usa salario diario × cantidad × factor y se ejecuta sin código ingresado por el usuario. El concepto recurrente se aplica a los períodos elegibles del contrato. El de aplicación única queda reservado al aprobar una planilla oficial.

La planilla guarda importes y parámetros del cálculo, separa las bases de ISSS, AFP e ISR y presenta los conceptos adicionales en la boleta. Las planillas históricas conservan sus importes. Los nuevos datos de auditoría corresponden a cálculos realizados con esta versión.

En la ficha de la compañía, configure **Contabilidad de nómina** con un diario de operaciones varias y sus cuentas. Las nuevas planillas oficiales creadas con esa configuración siguen **Borrador → Calculada → En revisión → Aprobada → Contabilizada → Pagada → Cerrada**. Contabilizar y registrar el pago requiere permisos de Contabilidad y administración de RRHH. El pago se registra conciliando un egreso bancario existente contra la cuenta de nómina. Para anular un asiento aplicado a una planilla sin pagos, use **Revertir asiento**. Las diferencias posteriores de planillas pagadas se gestionan con una operación de ajuste. Las compañías sin diario configurado mantienen el flujo anterior.


## Préstamos y anticipos

Abra **Empleados → Operación mensual → Préstamos → Préstamos**. En un préstamo nuevo genere el calendario,
adjunte el documento firmado y envíe la solicitud. El responsable de RRHH registra la referencia
de autorización de descuento, evalúa la capacidad y aprueba las condiciones. Confirme el desembolso
con su fecha y referencia reales. Cuando la compañía usa Contabilidad de planilla, seleccione
también el asiento contabilizado del desembolso o abono. Los anticipos salariales siguen vinculados
a su quincena de origen y usan el cálculo neto del período.

**Calendario de pagos** presenta cuotas y saldos. **Movimientos** registra el desembolso, los abonos
extraordinarios y los descuentos de planillas oficiales cerradas, con sus referencias y sus asientos
cuando corresponda. Los abonos reducen primero las cuotas más antiguas y la última cuota absorbe
el redondeo. El interés acordado se distribuye proporcionalmente sobre lo efectivamente pagado y
se contabiliza por separado cuando existe integración contable.

Configure el fundamento del descuento de cada tipo de préstamo aplicable en El Salvador y el
porcentaje de capacidad interno. Una planilla aprobada reserva sus cuotas. Si se anula mediante
reversión contable antes del pago, se libera la reserva. Los descuentos de planillas cerradas y
pagadas conservan su historial y requieren tramitar un ajuste autorizado. Consulte **Saldos tras
retiro** para recuperar saldos mediante abonos documentados, incluidos anticipos pendientes.
Los préstamos anteriores conservan los abonos registrados en sus cuotas. La pestaña **Movimientos**
incorpora las operaciones registradas a partir de esta versión.

## Parámetros legales de El Salvador

Abra **Empleados → Configuración → Parámetros legales de El Salvador** como gerente de RRHH.
El menú reúne ISSS, AFP, tablas y recálculos de ISR, salario mínimo, aguinaldo, vacaciones,
horas extras, jornada nocturna, indemnización, renuncia, incapacidades y asuetos.

Para aplicar una reforma, use **Nueva versión**, indique la fecha de entrada en vigor, la
referencia normativa, el responsable y el respaldo de autorización. **Autorizar** habilita
el borrador y termina la versión inmediatamente anterior del mismo ámbito el día previo,
si ambas vigencias se superponen. Una fecha final explícita requiere prever la versión
que se aplicará al día siguiente. El historial de autorización queda en el registro.
Los datos cargados antes de este flujo se muestran como **Vigencia anterior**.

La planilla conserva las bases, tasas e importes calculados al cerrar. La autorización
se bloquea cuando alteraría el intervalo de una planilla oficial aprobada o cerrada.
Los parámetros específicos por compañía requieren el mismo respaldo que los compartidos.
Los asuetos extraordinarios se registran con un intervalo y el decreto correspondiente.
El recálculo de ISR usa la tabla acumulada vigente y mantiene la aplicación a nómina
en el flujo de revisión y autorización fiscal.

## Integración contable de nómina

Configure el diario de operaciones varias y las cuentas en la ficha de la compañía,
pestaña **Contabilidad de nómina**. Las cuentas específicas de ingresos, deducciones y
aportaciones se configuran en **Conceptos salariales** dentro de la compañía correspondiente.
El asiento separa gasto, obligaciones y recuperaciones.

El centro de costo del contrato se aplica al 100 % si no hay distribución explícita.
Cuando hay una distribución, debe sumar 100 % en cada plan analítico utilizado.
Al enviar la planilla a revisión se conserva esa distribución y se usa en las líneas de gasto.
Los recibos, obligaciones y recuperaciones se registran en sus cuentas contables.

La fecha contable predeterminada es el fin del período de nómina. Si Contabilidad ya cerró
esa fecha, devuelva la planilla a borrador, indique una fecha abierta igual o posterior al
fin del período y apruebe nuevamente. La planilla muestra sus asientos y cada asiento
identifica la planilla de origen. **Registrar pago y fecha fiscal** concilia la salida
bancaria clasificada en la cuenta de salarios por pagar, con soporte para pagos parciales.
La reversión de una planilla contabilizada sin pago genera un asiento inverso en una fecha
abierta. Para una planilla que ya tiene pagos, la operación requiere un ajuste autorizado.
