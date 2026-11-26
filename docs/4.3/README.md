# Guía técnica de la plataforma 4.3

[Portada y roles](../../README.md) · [Inventario HTTP](apis.md) · [Swagger de producción](https://100-30-4-62.nip.io/docs)

## Persistencia y alcance

El esquema de RDS conserva las seis tablas históricas (`vehiculos`, `comandos`, `estado_vehiculo`, `historial_comandos`, `demos` y `demo_movimientos`). Las doce tablas 4.3 incorporan inventario, capacidades, identidad, titularidad, reservas, tickets, auditoría y DEMOS. La unidad 4.3 conserva el ID legado. Las DEMOS privadas quedan delimitadas por unidad y versión de titularidad, y las DEMOS de fábrica por modelo.

La reserva de invitado es exclusiva durante 120 segundos. La API comprueba su vigencia al operar y el acceso se puede cerrar o revocar. En 4.3 el comprador y el invitado operan dentro de la unidad autorizada. El administrador realiza la gestión comercial desde las rutas de administración.

La habilitación del comprador se guarda por modelo en `iot_capacidad.habilitada` y se combina con los comandos activos de cada unidad vendida. Las diagonales requieren sus dos cardinales y su propia capacidad habilitados. DETENER es obligatorio. El permiso de invitado conserva su indicador independiente y se aplica en la unidad de exhibición reservada.

## Transporte y DEMOS

El navegador inicia una sesión bearer, pide un ticket WSS por conexión y recibe eventos asociados a su unidad. El canal WSS del dispositivo valida una credencial diferente. El endpoint `GET /plataforma/vehiculos/{vehicle}/despacho` informa si hay un enlace de dispositivo disponible para despacho. Por separado, REST confirma aceptación o persistencia y WSS informa eventos observados. La actuación de la unidad 1 se comprobó físicamente. La unidad lógica 4 carece de dispositivo.

El comprador puede iniciar la DEMO programada del servidor y solicitar su cancelación. Para `DEMO_ORIGINAL` (64), FastAPI exige titularidad, enlace de despacho compatible y ausencia de DEMO programada activa. La interrupción física comprobada es CLAXON (128). DETENER (0) libera las salidas del ESP8266 y por sí solo no garantiza interrumpir la secuencia autónoma. La interfaz distingue los indicadores de la API, RDS, WSS del navegador y despacho.

Las DEMOS privadas y de fábrica conservan sus pasos. FastAPI verifica el catálogo efectivo al preparar la ejecución y antes de aplicar y despachar cada paso. Si un cambio invalida la secuencia en marcha, el siguiente paso queda bloqueado y se emite `demo_error`. El guardado del modelo y el despacho de pasos se coordinan en el proceso único del servicio.

Guardar una revocación cierra el acceso a órdenes posteriores. Para un movimiento individual ya recibido, coordinar DETENER antes del cambio. El firmware de referencia libera las direcciones sostenidas a los 12 segundos de la última orden recibida y temporiza localmente los pasos programados ya iniciados. El backend carece de confirmación física de las salidas.

El servidor sólo puede solicitar el arranque de la secuencia autónoma del mando. Exige los trece comandos de referencia habilitados y activos, incluido CLAXON, porque su secuencia interna queda fuera del control de la API. Si hay un arranque pendiente para una unidad del modelo, la API pide CLAXON antes de aceptar una revocación. FastAPI pierde el indicador en memoria al reiniciar. El firmware de referencia intenta interrumpir con Q7 si todavía recuerda el arranque en una pérdida de enlace o al vencer el temporizador local. Ni ese intento, ni el envío de CLAXON, ni un reinicio confirman el reposo mecánico.

## Migración de la habilitación

`004_capacidad_habilitada.sql` agrega una columna con valor inicial verdadero y una restricción para DETENER. Conserva las claves, los comandos de unidad y las DEMOS. El portal envía `habilitada` por capacidad. Un PUT de un cliente anterior que omite ese campo conserva el indicador existente.

Para una ventana autorizada, verificar que el mando esté en reposo y mantener el despacho inhibido. Respaldar el esquema, aplicar la migración, actualizar la API y luego el portal. Comprobar el catálogo, la revocación en una sesión abierta y una DEMO con despacho inhibido antes de habilitarlo. Para revertir, conservar la columna y sus valores. Volver al portal anterior y a la API anterior sólo con el despacho inhibido, ya que la API anterior omite este indicador al autorizar.

## Verificación local

Ejecuta estos comandos desde la raíz, con Python y un entorno virtual activo.

```powershell
python -m pip install -r requirements-dev.txt
$env:IOT43_MYSQL_TEST = '0'
python -m pytest -q
```

La suite de integración `tests/test_platform43_mysql.py` usa MySQL de laboratorio en `127.0.0.1:33343` y `build/mysql43`. Prepara la instancia desde PowerShell con los binarios de MySQL 8.4 y un esquema legado vacío. El fixture sintético permite repetir la integración con las tablas y procedimientos necesarios para las pruebas.

```powershell
.\scripts\setup-local43.ps1 -MySqlBin 'RUTA_BIN_MYSQL' -HistoricalSql 'tests/fixtures/platform43_schema_synthetic.sql'
$env:IOT43_MYSQL_TEST = '1'
python -m pytest -q tests/test_platform43_mysql.py
```

Para la integración del navegador, establece `APP_ENV=development`, `PLATFORM43_ENABLED=true` y `PLATFORM43_DISPATCH=false` en el entorno local. Ejecuta `python -m scripts.local43` en loopback (puerto 8043). El laboratorio valida el directorio de datos de MySQL y deja el despacho inhibido.

La rama de publicación aprobó 359 pruebas de Pytest y 834 subpruebas con MySQL aislado, además de la integración del invitado desde Chrome con despacho inhibido. El inventario de 41 operaciones HTTP se cotejó con el OpenAPI local. La instalación 4.3 y el registro «GO: Instalar verificado» corresponden al reporte del propietario. La identidad binaria del firmware y nuevas pruebas físicas, colaborativas o de migración productiva quedan fuera de la verificación local.
