# Instalación y actualización en Odoo 18

La rama `18.0` usa los modelos de Odoo 18. Usa `hr.contract` directamente y Odoo carga los grupos y las vistas según el orden del manifiesto. Odoo 19 requiere una rama con sus dependencias, vistas y modelos, además de una migración explícita de las referencias históricas de contratos a versiones de empleado.

## Instalación limpia

Con una configuración de Odoo 18 que incluya el addon y sus dependencias en `addons_path`, ejecute en una base nueva de QA.

```sh
./odoo-bin -c odoo.conf -d velatek_qa_limpia -i rrhh_velatek_sv --without-demo=all --test-tags=/rrhh_velatek_sv --stop-after-init
```

Verifique el acceso a empleados y contratos, preplanilla y planilla, así como el renderizado de los dos widgets OWL, una boleta PDF y una exportación XLSX.

## Actualización con registros existentes

1. Restaure una copia de la base y su filestore en una instancia de QA. Registre los IDs y totales de una muestra de contratos, documentos, preplanillas, planillas, préstamos y prestaciones.
2. Despliegue el código nuevo y ejecute la actualización.

   ```sh
   ./odoo-bin -c odoo.conf -d velatek_qa_copia -u rrhh_velatek_sv --test-tags=/rrhh_velatek_sv --stop-after-init
   ```

3. Compare los IDs, estados, totales y adjuntos de la muestra. Abra las vistas vigentes y compruebe los reportes y la descarga XLSX.
4. Revise las personalizaciones de assets. La migración previa actualiza las rutas exactas usadas en `ir.asset.path` e `ir.asset.target`. Cualquier patrón personalizado que apunte a la carpeta anterior `static/src/components/` debe adaptarse a las carpetas `js`, `xml` o `scss`. Los addons externos que importen los componentes por su nombre de módulo JS también requieren actualizar la ruta.

Los archivos Python cambiaron de ubicación dentro del mismo addon. Odoo registra los modelos bajo el mismo nombre de módulo y reutiliza las tablas, relaciones y referencias XML existentes. Se conservan las migraciones publicadas.

## Validación multiempresa

Ejecute las pruebas específicas de la versión `18.0.1.11.0` con `--test-tags=velatek_multi_company`. En una copia representativa, compare un usuario autorizado solo para A con un usuario autorizado para A y B. Pruebe el segundo usuario con A seleccionada y luego con ambas compañías habilitadas.

- Confirme que búsquedas, accesos por ID y exportaciones solo devuelvan operaciones de las compañías habilitadas.
- Intente crear o trasladar a B una operación con solo A habilitada. Compruebe que un empleado con autoservicio no vea sus beneficiarios de B desde A.
- Con ambas compañías habilitadas, intente asociar un contrato, una cuota o una preplanilla de B a una operación de A. La operación debe rechazarse.
- Cree empleados y préstamos en ambas compañías y confirme que cada compañía avance su propia numeración.
- En la copia, revise los registros históricos que identifique la migración, incluyendo beneficiarios sin empleado, relaciones entre compañías y duplicados que impidan instalar las restricciones. Conserve los IDs y concilie la compañía con el origen real de cada operación.

## Validación del expediente

La versión `18.0.1.12.0` requiere `hr_maintenance` para mostrar los equipos asignados. Ejecute las pruebas con `--test-tags=velatek_employee_history`.

1. Cree un empleado con DUI en nueve dígitos y verifique su formato, el NIT homologado y el código automático.
2. Cree un contrato y registre un cambio de cargo y un aumento salarial. Archive al empleado mediante el asistente de salida y cierre el contrato anterior.
3. Abra el empleado con el filtro **Archivado**, elija **Recontratar** y guarde un contrato nuevo. Confirme que la ficha conserva el código, los documentos, el contrato anterior, la salida, el cambio salarial y la reactivación.
4. Confirme que otro expediente de la misma compañía no pueda reutilizar el DUI del empleado archivado y que una cuenta sin permisos de RRHH no tenga acceso al historial privado.

Si la migración detecta identificadores repetidos después de normalizar su formato, revise los IDs y compañías que indica el error antes de reintentar la actualización.

## Validación de contratos

En la versión `18.0.1.13.0`, ejecute las pruebas con `--test-tags=velatek_contract_workflow`. Los campos nuevos se incorporan durante la actualización mediante el ORM. Los estados nativos de los contratos existentes se conservan.

- En **Empleados → Contratos**, envíe un contrato a revisión, apruébelo como responsable, genere su documento y registre la firma con el archivo adjunto. Active el contrato desde su fecha de inicio.
- Intente aprobar otro contrato del mismo empleado con fechas superpuestas. Verifique que la fecha inicial de una renovación sea posterior al fin del contrato anterior.
- Registre un aumento efectivo el día 6 de una quincena. Verifique el salario anterior en la quincena previa, el prorrateo en la quincena del cambio y el nuevo salario completo en la siguiente. Si la quincena afectada está oficialmente validada o cerrada, el cambio debe rechazarse.
- En **Ajustes → Empleados**, revise la anticipación del aviso de vencimiento de contratos para la compañía. La tarea programada nativa crea la actividad para el responsable del contrato.

## Validación de preplanilla

En la versión `18.0.1.14.0`, ejecute las pruebas con `--test-tags=velatek_prepayroll_review`.

1. Guarde una preplanilla con empresa, período y tipo. Revise que cargue los empleados elegibles y que **Revisión** muestre marcaciones, descuentos estimados y advertencias.
2. Registre una comisión con la referencia de autorización de Ventas. Verifique que se incorpore después de la aprobación de la incidencia.
3. Recalcule una línea y luego pulse **Recalcular todo** diez veces. Compare líneas, asignaciones, ingresos, deducciones y neto con el primer resultado.
4. En una simulación, verifique que la planilla de prueba conserve el estado y saldo de las cuotas y que no se creen asientos contables.

## Validación del motor de planilla

En la versión `18.0.1.15.0`, ejecute las pruebas con `--test-tags=velatek_payroll_engine`.

- Compare un cálculo independiente de salario ordinario, ingresos no sujetos a todos los tributos, deducciones, aportaciones patronales y neto con **Auditoría de cálculo** y la boleta. Use los parámetros vigentes de la compañía.
- Pruebe un concepto recurrente y uno de aplicación única. Confirme que el segundo se reserve al aprobar, que una simulación no lo reserve y que editar el catálogo no altere importes aprobados.
- Configure el diario y cuentas de una compañía de QA. Calcule, envíe a revisión, apruebe y contabilice. Compruebe el balance del asiento. Clasifique un egreso bancario en la cuenta de remuneraciones de ese asiento y concílielo desde **Registrar pago y fecha fiscal**.
- Pruebe la reversión de otra planilla contabilizada sin pagos y compruebe que se conserven ambos asientos. Pruebe una operación posterior de ajuste para una planilla pagada.

La actualización se detiene si encuentra dos planillas ordinarias oficiales activas para las mismas fechas, compañía y frecuencia. El aviso incluye los IDs que requieren conciliación.

## Correcciones de ISR y conceptos duplicados

La versión `18.0.1.16.0` utiliza la tabla mensual para ISR catorcenal y otros períodos especiales. Convierte la base al equivalente de 30 días y lleva la retención al período antes de redondear. La tabla catorcenal anterior queda archivada para conservar sus referencias. Se corrigieron los límites de los tramos mensuales, quincenales y semanales, incluido el inicio del cuarto tramo semanal.

Registre una referencia de autorización inequívoca al combinar bonos o comisiones del catálogo con incidencias en una línea. La simulación muestra una advertencia cuando ambos orígenes coinciden o falta la referencia de la incidencia. Una planilla oficial con ese conflicto requiere corregir las fuentes antes de aprobar.

En compañías con país El Salvador, el flujo ordinario oficial desde junio de 2025 exige configurar la fecha de control de salario mínimo y los sectores aplicables. Las planillas aprobadas o cerradas conservan sus resultados. Si una planilla sigue en revisión con una fórmula anterior, devuélvala a borrador y recalcule antes de aprobar.
