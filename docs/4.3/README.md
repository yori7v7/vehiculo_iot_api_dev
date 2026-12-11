# Guía técnica de la plataforma 4.3

> Antecedente de la plataforma. Roles, datos y permisos siguen como referencia. Para el turno físico, el ACK, los trece comandos y DEMO_ORIGINAL, consulta el [cierre 5.4](../../README.md).

[Portada y roles](../../README.md) · [Inventario HTTP](apis.md) · [Actualización y reversión](actualizacion-permisos.md) · [Guía del frontend](https://github.com/yori7v7/control-iot-u4/blob/main/assets/docs/4.3/README.md) · [Swagger de producción](https://100-30-4-62.nip.io/docs)

## Arquitectura e instalación

GitHub Pages sirve las vistas de Administración, Control y Monitoreo. Caddy termina TLS en EC2 y reenvía las solicitudes HTTPS y los canales WSS a FastAPI en loopback. `MySQLDatabase` y los repositorios encapsulan la persistencia en RDS MySQL 8.4.9. `Identity` representa la sesión. `DemoExecutionManager` coordina el ciclo de ejecución y `AuthorizedDemo` comprueba el alcance de cada paso. `PlatformEvents` separa los eventos del navegador del enlace de despacho al dispositivo.

El árbol `app/` contiene la API y `app/platform43/` reúne las rutas, autorización y modelos 4.3. `scripts/migrations/` conserva el esquema por etapas y `tests/` incluye la integración de laboratorio. El paquete y el procedimiento de instalación productiva se gestionan por el canal operativo privado. La [guía de actualización](actualizacion-permisos.md) deja constancia de la secuencia, la verificación y la reversión. Las instrucciones de [EC2 para la práctica 2.6](../despliegue_ec2.md) se conservan como antecedente.

## Persistencia y alcance

El esquema de RDS conserva las seis tablas históricas (`vehiculos`, `comandos`, `estado_vehiculo`, `historial_comandos`, `demos` y `demo_movimientos`). Las doce tablas 4.3 incorporan inventario, capacidades, identidad, titularidad, reservas, tickets, auditoría y DEMOS. La unidad 4.3 conserva el ID legado. Las DEMOS privadas quedan delimitadas por unidad y versión de titularidad, y las DEMOS de fábrica por modelo.

El administrador gestiona inventario, asignaciones, versiones de titularidad, capacidades, reservas y DEMOS de fábrica. El comprador opera unidades vendidas de su titularidad. El invitado usa exclusivamente la unidad de exhibición lógica ID 4, sin dispositivo físico, con una reserva exclusiva de 120 segundos. La API comprueba la vigencia de sesión y reserva al operar. El cierre o la revocación terminan el acceso.

## Permisos efectivos por modelo

| Concepto | Alcance |
| --- | --- |
| Capacidad registrada | El par `codigo` y `nombre` identifica un comando del modelo. El cambio de catálogo se rechaza si el modelo tiene unidades o DEMOS referenciadas. |
| Habilitación operativa | `iot_capacidad.habilitada` se guarda con **Actualizar modelo**. Las casillas generales aplican a todas las unidades vendidas de ese modelo. La titularidad autoriza el acceso a una unidad y la habilitación define qué comandos puede usar su comprador. |
| Permiso de invitado | `iot_capacidad.invitado` se administra de forma independiente. Rige para la exhibición reservada y conserva su alcance al editar la habilitación del comprador. |

El catálogo efectivo del comprador combina las capacidades habilitadas con los comandos activos de la unidad. Cada diagonal requiere su propia capacidad y sus dos cardinales. RETROCEDER (código 2) es requisito de las diagonales 6 y 10. DETENER (código 0) debe permanecer habilitado en el modelo y disponible como comando activo de la unidad para operar desde el portal.

Tras un guardado aceptado, Administración vuelve a leer el modelo persistido. La consola abierta del comprador consulta el despacho periódicamente y compara `revision_comandos` con sus IDs efectivos. Al detectar una diferencia, vuelve a consultar los comandos y los datos de DEMO sin requerir una recarga de página. FastAPI calcula el permiso vigente antes de persistir o despachar una orden, incluso si el navegador aún conserva el catálogo anterior.

## Transporte y DEMOS

El navegador inicia una sesión bearer, pide un ticket WSS por conexión y recibe eventos asociados a su unidad. El canal WSS del dispositivo valida una credencial diferente. `GET /plataforma/vehiculos/{vehicle}/despacho` informa sobre la disponibilidad del enlace autorizado. HTTP 200 acredita aceptación o persistencia según la operación. WSS conectado indica que el navegador tiene un canal de eventos. **DESPACHO SIN ACK** indica que hay un enlace de dispositivo disponible sin acuse de actuación. La confirmación mecánica requiere observación física.

El comprador puede iniciar la DEMO programada del servidor y solicitar su cancelación. Para `DEMO_ORIGINAL` (64), FastAPI exige titularidad, enlace de despacho compatible y ausencia de DEMO programada activa. La interrupción física comprobada es CLAXON (128). DETENER (0) libera las salidas del ESP8266 y por sí solo no garantiza interrumpir la secuencia autónoma. La interfaz distingue los indicadores de la API, RDS, WSS del navegador y despacho.

Las DEMOS privadas se limitan al titular, la unidad y la versión de titularidad. El administrador gestiona las DEMOS de fábrica, que se ofrecen por modelo cuando están activas. Al guardar una secuencia, sus códigos deben pertenecer al modelo. La edición de habilitaciones conserva los pasos registrados. Para ejecutar, FastAPI requiere el catálogo efectivo de la unidad, excluye `DEMO_ORIGINAL` como paso programado y comprueba los límites de duración de CLAXON. Verifica los permisos al preparar la ejecución y antes de aplicar y despachar cada paso. Si un cambio invalida la secuencia en marcha, bloquea el siguiente paso y emite `demo_error`. El guardado del modelo y el despacho de pasos se coordinan en el proceso único del servicio.

Guardar una revocación cierra el acceso a órdenes posteriores. Para un movimiento individual ya recibido, coordinar DETENER antes del cambio. El firmware de referencia libera las direcciones sostenidas a los 12 segundos de la última orden recibida y temporiza localmente los pasos programados ya iniciados. El backend carece de confirmación física de las salidas.

El servidor sólo puede solicitar el arranque de la secuencia autónoma del mando. Exige los trece comandos de referencia habilitados y activos, incluido CLAXON, porque su secuencia interna queda fuera del control de la API. Si hay un arranque pendiente para una unidad del modelo, la API pide CLAXON antes de aceptar una revocación. FastAPI pierde el indicador en memoria al reiniciar. El firmware de referencia intenta interrumpir con Q7 si todavía recuerda el arranque en una pérdida de enlace o al vencer el temporizador local. Ni ese intento, ni el envío de CLAXON, ni un reinicio confirman el reposo mecánico.

## Migración de la habilitación

La [migración 004](../../scripts/migrations/004_capacidad_habilitada.sql) se aplicó y verificó en MySQL 8.4.9. Agrega una columna `NOT NULL` con valor inicial verdadero y un `CHECK` para DETENER. Conserva claves, comandos de unidad, DEMOS, historiales, titulares y reservas. El portal envía `habilitada` por capacidad. Un PUT de un cliente anterior que omite ese campo conserva el indicador existente.

La [guía de actualización y reversión](actualizacion-permisos.md) describe los controles de preflight, respaldo, reanudación y reversión. La API anterior omite este indicador al autorizar. La reversión ensayada restaura los archivos anteriores con despacho inhibido y conserva la columna y sus valores.

## Verificación local

Ejecuta estos comandos desde la raíz, con Python y un entorno virtual activo.

```powershell
python -m pip install -r requirements-dev.txt
$env:IOT43_MYSQL_TEST = '0'
python -m pytest -q
```

La [suite de integración](../../tests/test_platform43_mysql.py) usa MySQL de laboratorio en `127.0.0.1:33343` y `build/mysql43`. Prepara la instancia con los binarios de MySQL 8.4 y el [esquema legado sintético](../../tests/fixtures/platform43_schema_synthetic.sql). El script de laboratorio carga el fixture y aplica las migraciones 4.3, incluida 004.

```powershell
.\scripts\setup-local43.ps1 -MySqlBin 'RUTA_BIN_MYSQL' -HistoricalSql 'tests/fixtures/platform43_schema_synthetic.sql'
$env:IOT43_MYSQL_TEST = '1'
python -m pytest -q tests/test_platform43_mysql.py
```

Para la integración del navegador, establece `APP_ENV=development`, `PLATFORM43_ENABLED=true` y `PLATFORM43_DISPATCH=false` en el entorno local. Ejecuta `python -m scripts.local43` en loopback (puerto 8043). El laboratorio valida el directorio de datos de MySQL y deja el despacho inhibido.

## Resultados de la corrección

### Pruebas automatizadas y ensayos de laboratorio

| Ejecución reportada | Resultado |
| --- | --- |
| Reproducción anterior al parche | 1 prueba aprobada |
| Suite completa del backend | 371 pruebas y 834 subpruebas aprobadas |
| Reejecución de integración MySQL | 17 pruebas aprobadas |
| Frontend Node | 44 pruebas aprobadas |
| Chrome | 98 pruebas aprobadas |
| Integración Chrome, FastAPI y MySQL | 2 pruebas aprobadas |
| Migración sobre MySQL 8.4.9 | 1 prueba aprobada |
| Revisión posterior | 4 pruebas focalizadas de backend y 3 de Chrome aprobadas |

Las cifras corresponden a ejecuciones separadas, con cobertura que puede superponerse. Los ensayos de migración, repetición, respaldo, reanudación y reversión fueron satisfactorios. La integración en laboratorio cubrió la persistencia tras abrir otra sesión y reiniciar la aplicación, además de la denegación de una petición HTTP directa con un comando revocado sin añadir un registro al historial.

### Verificación productiva

Se aprobó el preflight, se verificó la aplicación de 004 en RDS MySQL 8.4.9 y se comprobaron FastAPI 4.3, la API local y pública, OpenAPI y GitHub Pages. Se verificó la revocación de RETROCEDER con una sesión abierta del comprador y actualización sin recargar. La evidencia de una petición HTTP directa al comando revocado corresponde a la prueba de laboratorio.

### Observación física reportada por el operador

Con el despacho rehabilitado, el operador reportó funcionamiento satisfactorio. Confirmó el bloqueo físico de RETROCEDER tras revocarlo y recuperó ese movimiento al rehabilitarlo. La prueba física individual se limitó a RETROCEDER. Se conservaron el firmware, el hardware, la titularidad, el comprador, las unidades y las reservas. El invitado continúa usando exclusivamente la unidad lógica 4. La identidad binaria del firmware instalado queda fuera de la verificación.

### Registro anterior a la corrección

El cierre anterior de 4.3 registró 359 pruebas de Pytest y 834 subpruebas, una integración del invitado en Chrome con despacho inhibido, el cotejo de 41 operaciones con el OpenAPI local y la confirmación de instalación por el propietario.
