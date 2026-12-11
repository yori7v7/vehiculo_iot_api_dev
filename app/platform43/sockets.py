"""WSS de navegador con ticket de un uso y canal de dispositivo independiente."""
import asyncio
import json
import logging
import time
from datetime import UTC, datetime
from hmac import compare_digest
from secrets import token_urlsafe
from uuid import uuid4

from anyio import CancelScope
from fastapi import APIRouter, HTTPException, Response, WebSocket, WebSocketDisconnect
from starlette.concurrency import run_in_threadpool

from app.errors.database import DatabaseError
from app.websocket.events import InitialStateEvent
from app.websocket.manager import WebSocketManager
from .models import Id
from .operations import check_buyer, state
from .physical_e import AUXILIARY, DEVICE_AUTH_S, PROTOCOL, Q6_PROTOCOL, VEHICLE, PhysicalChannel, Peer
from .security import Actor, Database, authorized_unit, digest, missing, one, unit

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/plataforma", tags=["4.3 WebSocket"])
ORIGINAL_PROTOCOL = "q6-q7-v1"


@router.post("/vehiculos/{vehicle}/ticket", status_code=201)
def new_ticket(vehicle: Id, actor: Actor, db: Database, response: Response):
    ticket = token_urlsafe(32)
    with db.transaction() as connection, connection.cursor() as cursor:
        authorized_unit(cursor, actor.key, vehicle)
        cursor.execute("INSERT INTO iot_ticket(huella,sesion,vehiculo,vence) VALUES(%s,%s,%s,UTC_TIMESTAMP(6)+INTERVAL 20 SECOND)",
                       (digest(ticket), actor.key, vehicle))
    response.headers["Cache-Control"] = "no-store"
    return {"ticket": ticket}


def consume(db, token, vehicle):
    with db.transaction() as connection, connection.cursor() as cursor:
        key = digest(token)
        ticket = one(cursor, "SELECT sesion FROM iot_ticket WHERE huella=%s AND vehiculo=%s AND vence>UTC_TIMESTAMP(6) FOR UPDATE", (key, vehicle))
        if not ticket:
            logger.debug("Ticket WSS ausente, caducado o asociado a otra unidad.")
            raise missing()
        actor, row = authorized_unit(cursor, ticket["sesion"], vehicle)
        cursor.execute("DELETE FROM iot_ticket WHERE huella=%s", (key,))
        return actor, row["version"]


class Subscription:
    def __init__(self, socket, db, vehicle, actor, version):
        self.socket = socket
        self.db = db
        self.vehicle = vehicle
        self.actor = actor
        self.version = version

    async def accept(self):
        await self.socket.accept(subprotocol="iot43")

    async def close(self, code=1000):
        await self.socket.close(code)

    def check(self, *, initial=False):
        with self.db.transaction(read_only=True) as connection, connection.cursor() as cursor:
            actor, row = authorized_unit(cursor, self.actor.key, self.vehicle)
            if row["version"] != self.version:
                raise missing()
            if initial:
                event = InitialStateEvent.from_state(self.vehicle, state(connection, self.vehicle, actor)).model_dump(mode="json")
                if self.vehicle == VEHICLE and actor.role == "usuario":
                    event["turno_fisico_wss"] = True
                return event

    async def send_json(self, event):
        await run_in_threadpool(self.check)
        await self.socket.send_json(event)


async def maintain(socket, validate):
    while True:
        try:
            message = await asyncio.wait_for(socket.receive(), timeout=2)
            if message["type"] == "websocket.disconnect":
                return
            await socket.close(code=1008)
            return
        except TimeoutError:
            await run_in_threadpool(validate)


async def maintain_buyer(sub, events):
    channel = events.physical
    acquired = asyncio.Event()

    async def authorize():
        while True:
            lease = channel.lease if channel.connection is sub else None
            if lease is None:
                try:
                    await asyncio.wait_for(acquired.wait(), timeout=2)
                except TimeoutError:
                    if channel.connection is not sub:
                        try:
                            await run_in_threadpool(sub.check)
                        except DatabaseError:
                            logger.warning("physical_turn transport=wss operation=idle_check result=database_error")
                acquired.clear()
                continue
            started = time.monotonic()
            try:
                revision = await run_in_threadpool(check_buyer, sub.db, sub.actor.key, sub.vehicle)
            except DatabaseError:
                logger.warning("physical_turn transport=wss operation=authorize result=database_error")
            except HTTPException:
                logger.warning("physical_turn transport=wss operation=authorize result=revoked")
                await channel.check_owner(sub, lease[1], None, started)
                raise
            else:
                elapsed = int((time.monotonic() - started) * 1000)
                if elapsed >= 500:
                    logger.warning("physical_turn transport=wss operation=authorize result=ok elapsed_ms=%d", elapsed)
                await channel.check_owner(sub, lease[1], revision, started)
            await asyncio.sleep(max(0, started + 1 - time.monotonic()))

    async def receive():
        while True:
            message = await sub.socket.receive()
            if message["type"] == "websocket.disconnect":
                return
            raw = message.get("text", "")
            try:
                data = json.loads(raw) if isinstance(raw, str) and len(raw) <= 256 else None
            except ValueError:
                data = None
            if not isinstance(data, dict) or data.get("tipo") not in ("turno_adquirir", "turno_renovar"):
                await sub.close(code=1008)
                return
            attempt = data.get("intento")
            provided = data.get("permiso_control")
            acquiring = data["tipo"] == "turno_adquirir"
            valid_permit = provided is None if acquiring else (
                isinstance(provided, str) and provided.isascii() and len(provided) == 43)
            if type(attempt) is not int or not 0 < attempt <= 2**53 - 1 or not valid_permit:
                await sub.close(code=1008)
                return
            started = time.monotonic()
            result = "revocado"
            reason = "dispatch_inhibited"
            token = None
            if events.dispatch:
                try:
                    revision = await run_in_threadpool(check_buyer, sub.db, sub.actor.key, sub.vehicle) if acquiring else None
                    if not acquiring or revision[0] == sub.version:
                        token = await channel.claim(sub.actor.key, provided, revision, connection=sub,
                                                    verified_at=started, acquire_id=attempt)
                        if acquiring:
                            reason = channel.lease_status()
                        else:
                            reason = channel.owner_status(sub.actor.key, provided)
                        if reason == "ok" and not token:
                            reason = "claim_refused"
                    else:
                        reason = "revision_changed"
                except DatabaseError:
                    result = "temporal"
                    reason = "buyer_database_error"
                except HTTPException:
                    result = "revocado"
                    reason = "buyer_access_denied"
            if token:
                result = "ok"
                if acquiring:
                    acquired.set()
            elapsed = int((time.monotonic() - started) * 1000)
            if acquiring or not token or elapsed >= 500:
                logger.warning("physical_turn transport=wss operation=%s result=%s reason=%s elapsed_ms=%d intento=%d",
                               "acquire" if acquiring else "renew", result, reason, elapsed, attempt)
            await sub.socket.send_json({"tipo_evento": "turno_fisico", "id_vehiculo": sub.vehicle,
                                        "intento": attempt, "resultado": result, "permiso_control": token,
                                        "vigencia_ms": channel.remaining_ms() if token else 0,
                                        "procesamiento_ms": elapsed})

    tasks = [asyncio.create_task(work()) for work in (receive, authorize)]
    try:
        done, _ = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
        for task in done:
            task.result()
    finally:
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)


@router.websocket("/ws/vehiculos/{vehicle}")
async def browser(socket: WebSocket, vehicle: Id, db: Database):
    app = socket.app.state
    protocol = socket.scope.get("subprotocols", [])
    if (socket.headers.get("origin") not in app.platform_origins or len(protocol) != 2
            or protocol[0] != "iot43" or len(protocol[1]) != 43 or not protocol[1].isascii()):
        await socket.close(code=1008)
        return
    sub = None
    try:
        actor, version = await run_in_threadpool(consume, db, protocol[1], vehicle)
        sub = Subscription(socket, db, vehicle, actor, version)
        await app.websocket_manager.connect(vehicle, sub, lambda: run_in_threadpool(sub.check, initial=True))
        if vehicle == VEHICLE:
            app.websocket_manager.controllers.setdefault(actor.key, set()).add(sub)
        if vehicle == VEHICLE and actor.role == "usuario":
            await maintain_buyer(sub, app.websocket_manager)
        else:
            await maintain(socket, sub.check)
    except asyncio.CancelledError:
        pass
    except (HTTPException, DatabaseError, WebSocketDisconnect, RuntimeError) as error:
        logger.debug("Conexión WSS 4.3 cerrada (%s, estado %s, ticket consumido %s).",
                     type(error).__name__, getattr(error, "status_code", None), bool(sub))
        try:
            await socket.close(code=1008)
        except RuntimeError:
            pass
    finally:
        if sub:
            with CancelScope(shield=True):
                if vehicle == VEHICLE:
                    await app.websocket_manager.controller_lost(sub.actor.key, sub)
                await app.websocket_manager.disconnect(vehicle, sub, close=False)


def verify_device(db, vehicle, key):
    with db.transaction(read_only=True) as connection, connection.cursor() as cursor:
        row = unit(cursor, vehicle)
        if not (row["activo"] and row["modelo_activo"] and row["dispositivo"]
                and compare_digest(row["dispositivo"], key)):
            raise missing()
        return time.monotonic()


class PlatformEvents(WebSocketManager):
    """La telemetría de navegador y las órdenes a hardware usan canales distintos."""

    def __init__(self, *, dispatch, device_connections):
        super().__init__()
        self.dispatch = dispatch
        self.device_connections = device_connections
        self.devices = {}
        self.device_lock = asyncio.Lock()
        self.original_pending = set()
        self.physical = PhysicalChannel(self.report_physical)
        self.controllers = {}

    async def controller_lost(self, actor, sub):
        slots = self.controllers.get(actor)
        if slots is None:
            return
        slots.discard(sub)
        if not slots:
            self.controllers.pop(actor, None)
        async with self.physical.lease_lock:
            bound = self.physical.connection
            if self.physical.lease and self.physical.lease[0] == actor and (
                    bound is sub or (bound is None and not slots)):
                await self.physical.revoke()

    async def report_physical(self, phase, frame):
        await super().broadcast(VEHICLE, {
            "tipo_evento": phase, "id_evento": uuid4().hex, "id_vehiculo": VEHICLE,
            "id_movimiento": frame.event, "codigo": frame.code, "duracion_ms": frame.millis,
            "timestamp": datetime.now(UTC).isoformat(),
        })

    def dispatch_status(self, vehicle):
        if vehicle == VEHICLE:
            ready = self.physical.ready()
            peer = self.physical.peer
            return {"estado": ("inhibido" if not self.dispatch else
                               "disponible_con_ack" if ready else "sin_dispositivo"),
                    "protocolo_dispositivo": PROTOCOL, "dispositivo_listo": ready,
                    "demo_original": bool(self.dispatch and ready and peer and peer.original),
                    "demo_original_pendiente": bool(peer and peer.original_active())}
        device = self.devices.get(vehicle)
        return {
            "estado": "inhibido" if not self.dispatch else "sin_dispositivo" if device is None else "disponible_sin_ack",
            "demo_original": bool(self.dispatch and device and device[2]),
            "demo_original_pendiente": vehicle in self.original_pending,
        }

    async def to_device(self, vehicle, event, should_send=None):
        if not self.dispatch:
            return "inhibido"
        if vehicle == VEHICLE:
            if should_send is not None and not should_send():
                return "cancelado"
            kind, code = event["tipo_evento"], event.get("codigo")
            if kind in ("demo_fin", "demo_cancelada", "demo_error"):
                await self.physical.emit("s")
                self.physical.demo_lease = None
            elif kind in ("movimiento", "demo_movimiento") and (code == 0 or self.physical.valid_lease()):
                if code == 64 and (kind != "movimiento" or not self.dispatch_status(vehicle)["demo_original"]):
                    return "inhibido"
                def allowed():
                    if kind == "demo_movimiento":
                        demo = self.physical.demo_lease
                        return bool(demo and demo[2] == event["id_demo"] and self.physical.owns(*demo[:2]))
                    return code == 0 or authorized()
                authorized = event.get("_authorized", lambda: False)
                millis = min(event["duracion_ms"], 300) if code in AUXILIARY else event["duracion_ms"]
                await self.physical.emit("d" if kind == "demo_movimiento" else "m",
                                         code, millis, event["id_evento"], allowed)
            return "canal_firmado"
        kind, code = event.get("tipo_evento"), event.get("codigo")
        async with self.device_lock:
            device = self.devices.get(vehicle)
            if device is None:
                return "sin_dispositivo"
            socket, validate, original_capable = device
            if code == 64 and (kind != "movimiento" or not original_capable or vehicle in self.original_pending):
                return "inhibido"
            if vehicle in self.original_pending and (kind != "movimiento" or code not in (0, 128)):
                return "inhibido"
            try:
                await run_in_threadpool(validate)
                if should_send is not None and not should_send():
                    return "cancelado"
                if code == 64:
                    # Un fallo tras empezar a enviar no demuestra que Q6 no se activó.
                    self.original_pending.add(vehicle)
                safe_fields = ("tipo_evento", "id_evento", "id_vehiculo", "codigo", "duracion_ms", "pausa_ms")
                await asyncio.wait_for(socket.send_json({key: event[key] for key in safe_fields if key in event}), timeout=1)
            except (TimeoutError, HTTPException, DatabaseError, RuntimeError, OSError, WebSocketDisconnect):
                self.devices.pop(vehicle, None)
                try:
                    await asyncio.wait_for(socket.close(code=1011), timeout=1)
                except (TimeoutError, RuntimeError, OSError, WebSocketDisconnect):
                    pass
                return "error_envio"
            if kind == "movimiento" and code == 128:
                self.original_pending.discard(vehicle)  # Solicitud despachada, sin confirmación mecánica.
            return "enviado_sin_ack"

    async def stop_device(self, vehicle):
        if vehicle == VEHICLE:
            await self.physical.revoke()
            return "inhibido" if not self.dispatch else "canal_firmado"
        return await self.to_device(vehicle, {
            "tipo_evento": "demo_cancelada", "id_vehiculo": vehicle, "id_evento": uuid4().hex,
        })

    async def broadcast(self, vehicle_id, event, *, should_send=None):
        if vehicle_id == VEHICLE and self.dispatch:
            visible = {key: value for key, value in event.items() if key != "_authorized"}
            await super().broadcast(vehicle_id, {**visible, "fisico": True}, should_send=should_send)
            await self.to_device(vehicle_id, event, should_send)
            return
        await self.to_device(vehicle_id, event, should_send)
        await super().broadcast(vehicle_id, event, should_send=should_send)

    async def close_all(self):
        if self.physical.peer:
            await self.physical.disconnect(self.physical.peer)
        async with self.device_lock:
            devices = tuple(self.devices.values())
            self.devices.clear()
        await self._close_clients(tuple(device[0] for device in devices), code=1001)
        await super().close_all()


@router.websocket("/ws/dispositivos/{vehicle}")
async def device(socket: WebSocket, vehicle: Id, db: Database):
    app = socket.app.state
    credentials = socket.headers.getlist("authorization")
    if (not app.websocket_manager.device_connections or socket.headers.get("origin") or len(credentials) != 1
            or not credentials[0].startswith("Bearer ") or len(credentials[0]) != 50):
        await socket.close(code=1008)
        return
    key = digest(credentials[0][7:])

    def validate():
        return verify_device(db, vehicle, key)

    events = app.websocket_manager
    if vehicle == VEHICLE:
        if socket.headers.getlist("x-iot-device") != [PROTOCOL] or not credentials[0].isascii():
            await socket.close(code=1008)
            return
        peer = Peer(socket, credentials[0][7:].encode("ascii"), validate,
                    original=socket.headers.getlist("x-iot-demo") == [Q6_PROTOCOL])
        try:
            peer.authorized_until = await run_in_threadpool(validate) + DEVICE_AUTH_S
            async with events.device_lock:
                if events.physical.peer is not None:
                    await socket.close(code=1008)
                    return
                await socket.accept()
                events.physical.peer = peer
            await events.physical.maintain(peer, lambda: events.dispatch)
        except (ValueError, OSError, TimeoutError, HTTPException, DatabaseError, WebSocketDisconnect, RuntimeError):
            logger.info("Canal firmado del montacargas cerrado.")
        finally:
            await events.physical.disconnect(peer)
        return
    accepted = False
    try:
        await run_in_threadpool(validate)
        original_capable = socket.headers.getlist("x-iot-demo") == [ORIGINAL_PROTOCOL]
        async with events.device_lock:
            if vehicle in events.devices:
                await socket.close(code=1008)
                return
            await socket.accept()
            accepted = True
            events.devices[vehicle] = (socket, validate, original_capable)
        await maintain(socket, validate)
    except (HTTPException, DatabaseError, WebSocketDisconnect, RuntimeError) as error:
        logger.debug("Conexión WSS 4.3 cerrada (%s).", type(error).__name__)
        try:
            await socket.close(code=1008)
        except RuntimeError:
            pass
    finally:
        if accepted:
            async with events.device_lock:
                current = events.devices.get(vehicle)
                if current and current[0] is socket:
                    events.devices.pop(vehicle)
