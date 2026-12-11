# Actualización incremental de permisos 4.3

> Histórico. La migración 004 y las precauciones descritas corresponden a esa instalación. Consulta el [contrato vigente de 5.4](../../README.md#rest-wss-y-turno-físico) para operar el turno físico.

[Guía técnica](README.md) · [Inventario HTTP](apis.md) · [Migración 004](../../scripts/migrations/004_capacidad_habilitada.sql) · [Guía del frontend](https://github.com/yori7v7/control-iot-u4/blob/main/assets/docs/4.3/README.md)

La actualización productiva está concluida. El delta de FastAPI partió de la revisión de permisos de invitado `63287b7`. Incluyó el código de autorización del comprador y la migración 004. El frontend corregido se verificó en GitHub Pages en `2345874d9eb213fe4270a52313f00a67b1f7102e`. Los paquetes, manifiestos de instalación, respaldos y scripts específicos del servidor se conservan por el canal operativo privado.

## Preparación y preflight

El preflight cotejó las huellas del release instalado con la referencia anterior y verificó los metadatos de MySQL 8.4.9 mediante TLS y una consulta de solo lectura. También comprobó que FastAPI 4.3 atendía en loopback y Caddy conservaba la terminación TLS. Se mantuvieron las tareas, el entorno Python y la configuración de acceso del corte inicial.

## Ventana productiva

1. Se inhibió el despacho y se verificó el respaldo local del backend. Antes del cambio de esquema se confirmó un snapshot disponible de RDS.
2. Se aplicó y verificó la migración 004. Se actualizaron los archivos y el manifiesto de FastAPI y se arrancó el servicio con el despacho todavía inhibido.
3. Se comprobaron la API local, la API pública HTTPS, la salud de la base, OpenAPI y la compatibilidad de CORS con GitHub Pages. El frontend se publicó después de aprobar la API y se cotejaron los JavaScript públicos con las huellas del delta.
4. Tras rehabilitarse el despacho, el operador reportó funcionamiento satisfactorio. Confirmó la revocación y rehabilitación física de RETROCEDER y la actualización de una sesión abierta del comprador sin recargar. El alcance de las comprobaciones de laboratorio y producción se detalla en los [resultados de la corrección](README.md#resultados-de-la-corrección).

La revocación impide órdenes posteriores. El dispositivo conserva el control sobre una orden que ya recibió. El firmware de referencia limita las direcciones sostenidas por un temporizador local y ejecuta localmente la duración de un paso programado ya iniciado. La actuación y el reposo mecánico se comprueban por observación física.

## Migración, reanudación y reversión

004 agrega `iot_capacidad.habilitada` con valor inicial verdadero y un `CHECK` que preserva DETENER. MySQL 8.4 aplica el único `ALTER TABLE` InnoDB como DDL atómico con commit implícito. Con el despacho inhibido, los metadatos permiten distinguir una migración pendiente, aplicada o incompatible. La reanudación ensayada conserva los valores cuando el esquema coincide y detiene el proceso ante una definición incompleta o incompatible.

La reversión ensayada parte del respaldo de la misma ventana y mantiene inhibido el despacho. Restaura el código y el manifiesto anteriores y conserva en RDS la columna y sus valores. La API anterior omite el indicador de habilitación al autorizar. El snapshot se conserva para recuperación ante desastre bajo control operativo. Los ensayos de repetición, respaldo, reanudación y reversión se hicieron en laboratorio. En producción se aplicó la actualización.

La DEMO original es autónoma en el mando. FastAPI registra el arranque pendiente en memoria y exige solicitar CLAXON antes de aceptar una revocación que afecte esa secuencia. DETENER libera las salidas del ESP8266, mientras el mando conserva su secuencia. El firmware de referencia puede intentar interrumpirla si pierde el enlace y aún recuerda el arranque, o al vencer su temporizador local. El estado en memoria se pierde al reiniciar FastAPI. Ni el estado del enlace ni el envío de CLAXON acreditan el estado mecánico.
