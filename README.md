# Vehículo IoT API · Plataforma 4.3 y Actividad 5.4

FastAPI autoriza, registra y despacha las órdenes del **Mini RC Forklift HJ2025-1D**, unidad **1**, serie **RC-IOT-001**. El backend final instalado y validado corresponde al commit [`aac24df`](https://github.com/yori7v7/vehiculo_iot_api_dev/commit/aac24df). El frontend validado corresponde a [`d3af3a1`](https://github.com/yori7v7/control-iot-u4/commit/d3af3a1).

[CONTROL oficial](https://yori7v7.github.io/control-iot-u4/) · [Beta](https://yori7v7.github.io/control-iot-u4/gemelo-beta/) · [API de producción](https://100-30-4-62.nip.io/) · [Swagger](https://100-30-4-62.nip.io/docs) · [OpenAPI](https://100-30-4-62.nip.io/openapi.json)

## Arquitectura y acceso

Caddy termina TLS en **AWS EC2 Windows** y enruta a FastAPI y al auxiliar de voz. **Amazon RDS MySQL 8.4.9** conserva inventario, capacidades, sesiones, tickets, reservas, movimientos, recorridos y auditoría. GitHub Pages aloja CONTROL y MONITOREO. AWS quedó apagado al cierre documental.

| Rol | Operación |
| --- | --- |
| Administrador | Gestiona clientes, modelos, inventario, permisos, titularidad, reservas y DEMOS de fábrica. Consulta la auditoría. |
| Comprador | Selecciona la unidad vendida y asignada desde **Cuenta → Mis vehículos**. Puede armar CONTROL físico, observar MONITOREO y gestionar recorridos privados según el catálogo efectivo. |
| Invitado | Solicita una reserva de hasta 120 segundos para la exhibición lógica ID 4. Su alcance incluye DETENER y AVANZAR según el catálogo. |

La identidad usa Argon2id y sesiones bearer con vigencia de 30 minutos para cuentas. Cada WSS de navegador consume un ticket de un solo uso que vence a los 20 segundos. El canal del ESP8266 verifica su credencial y usa mensajes y ACK firmados. El servidor revalida titularidad, vigencia y catálogo. La revocación o el vencimiento requieren un nuevo armado manual. [Inventario de API](docs/4.3/apis.md)

## REST, WSS y turno físico

- `POST /plataforma/sesion` abre una sesión. `GET /plataforma/vehiculos/{vehicle}/comandos` devuelve el catálogo efectivo. `POST /plataforma/vehiculos/{vehicle}/movimientos` recibe el `id_comando` de la unidad. En operación física usa el permiso, la duración y la modalidad cuando corresponda. La persistencia en RDS, el despacho y el ACK se distinguen.
- El WSS de navegador en `/plataforma/ws/vehiculos/{vehicle}` anuncia la capacidad de turno. CONTROL adquiere el permiso exclusivo mediante `turno_adquirir` y lo renueva con `turno_renovar`. FastAPI correlaciona cada respuesta por `intento` y entrega la vigencia en milisegundos.
- `POST /plataforma/vehiculos/{vehicle}/armado` sirve de respaldo con el mismo permiso. El cliente inicia HTTP a los 900 ms si WSS sigue pendiente. Acepta la primera confirmación válida antes del plazo compartido y cancela la otra solicitud. El turno del servidor conserva **3500 ms**. `DELETE .../armado` solicita la liberación.
- El WSS de dispositivo en `/plataforma/ws/dispositivos/{vehicle}` usa `iot43-e1`. El ESP8266 NodeMCU controla el **74HC595** y los optoacopladores **PC817**. DETENER tiene prioridad y el watchdog local neutraliza las salidas cuando vence su autorización.
- **MONITOREO** observa sin adquirir el turno. La pose del gemelo Three.js se estima a partir de las órdenes y los ACK. La observación física acredita la actuación mecánica. [Contrato del frontend](https://github.com/yori7v7/control-iot-u4/blob/main/assets/docs/5.4/contratos.md)

La [guía de CONTROL](https://github.com/yori7v7/control-iot-u4#usar-el-producto) documenta las cuatro modalidades, el modo Simulación, el registro lógico y el uso supervisado de la unidad física. [5.1 Gestos](https://yori7v7.github.io/practica-5-1-cv-iot/) · [5.2 Sensores](https://yori7v7.github.io/practica-5-2-sensores-iot/) · [5.3 Voz](https://yori7v7.github.io/practica-5-3-ia-iot/)

## Comandos y demostraciones

Los trece códigos son **0** DETENER, **1** AVANZAR, **2** RETROCEDER, **4** IZQUIERDA, **5** AVANZAR_IZQUIERDA, **6** RETROCEDER_IZQUIERDA, **8** DERECHA, **9** AVANZAR_DERECHA, **10** RETROCEDER_DERECHA, **16** LUCES, **32** VELOCIDAD, **64** DEMO_ORIGINAL y **128** CLAXON. Las direcciones se acotan a 5000 ms para mandos manuales, gestos y sensores, y a 10000 ms por voz extendida.

**DEMO_ORIGINAL** es un auxiliar ordinario de la unidad compatible. El firmware aplica un **único pulso Q6 de 300 ms**. El operador observó unos 15 segundos de funcionamiento autónomo. Los visores representan tres ciclos estimados en 15 segundos. DETENER solicita la cancelación mediante CLAXON. La parada mecánica ante pérdida del enlace sigue sin confirmarse. Las DEMOS programadas se ejecutan y cancelan con sus rutas y pasos propios. [Firmware](firmware/Excavadora_IoT_AWS/README.md)

## Evidencia y limitaciones

- En el cierre funcional se aprobaron **21 pruebas focalizadas de backend**. El diagnóstico aislado en EC2 con la cuenta real confirmó adquisición y renovación WSS, autorización REST hasta el punto previo a escribir y renovación HTTP con el mismo permiso.
- El usuario confirmó simulación y operación física del producto con las cuatro modalidades de CONTROL. El [workflow final de CONTROL](https://github.com/yori7v7/control-iot-u4/actions/runs/48738119236) registró 105 pruebas JavaScript y 18 de navegador aprobadas.
- Los estados de enlace y ACK describen la comunicación y la salida reportada. Sensores de posición y de elevación permitirían ajustar la pose, medir el error y comprobar el reposo mecánico directamente.

Los procedimientos de instalación inicial, migración de capacidades, API key 4.2, candidatos de banco y habilitación especial de Q6 quedan como antecedentes. [Plataforma 4.3](docs/4.3/README.md) · [Migración 004](docs/4.3/actualizacion-permisos.md) · [Entrada histórica 4.2](https://github.com/yori7v7/vehiculo_iot_api_dev/blob/37e08f9a5f6183738705805270490e67c322424d/README.md)

**Contexto académico.** Actividad 5.4 de Implementación de Soluciones IoT, Ingeniería en Sistemas Computacionales. Diego Yorel Castelán Silva (22200717), Tecnológico Nacional de México, Instituto Tecnológico de Pachuca. Docente Víctor Manuel Pinedo Fernández. Diciembre de 2026.
