"""Contratos de control y monitoreo de 4.2 detrás de autorización por unidad."""
import logging
import time
from typing import Annotated, Literal

from fastapi import APIRouter, Request, Response, Security
from fastapi.security import HTTPAuthorizationCredentials
from pydantic import Field, StrictInt
from starlette.concurrency import run_in_threadpool

from app.database.procedures import StoredProcedureExecutor
from app.models.commands import CommandResponse
from app.models.common import RequestModel
from app.models.demo_execution import DemoExecutionResponse
from app.models.demos import DemoResponse, DemoMovementResponse
from app.models.history import HistoryResponse
from app.models.movement import MovementRequest, MovementResponse
from app.models.state import StateResponse
from app.models.vehicles import VehicleResponse
from app.repositories.state import StateRepository
from app.repositories.vehicles import VehicleRepository
from app.websocket.publisher import MovementEventPublisher
from app.websocket.events import MovementEvent
from .capabilities import command_catalog, permits_original
from .demos import AuthorizedDemo, demo_entry, descriptions, operational_steps
from .models import Id
from .physical_e import DIRECTIONS, Q6_PULSE_MS, VEHICLE, duration
from .security import Actor, Database, all_rows, audit, authorized_unit, bearer, conflict, denied, digest, missing

router = APIRouter(prefix="/plataforma", tags=["4.3 Control y monitoreo"])
logger = logging.getLogger(__name__)

ControlToken = Annotated[str, Field(pattern=r"^[A-Za-z0-9_-]{43}$")]


class LeaseRequest(RequestModel):
    permiso_control: ControlToken | None = None


class PhysicalMovementRequest(MovementRequest):
    permiso_control: ControlToken | None = None
    duracion_ms: Annotated[StrictInt, Field(ge=0, le=10000)] | None = None
    modalidad: Literal["manual", "gestos", "sensores", "voz"] | None = None


def check_buyer(db, key, vehicle):
    with db.transaction(read_only=True) as connection, connection.cursor() as cursor:
        actor, row = authorized_unit(cursor, key, vehicle)
        if actor.role != "usuario" or not row["activo"] or not row["modelo_activo"]:
            raise missing()
        return (row["version"], tuple(sorted(command["id_comando"] for command in
                                             command_catalog(cursor, row, actor.role).values())))


LeaseCredential = Annotated[HTTPAuthorizationCredentials | None, Security(bearer)]


def lease_key(credentials):
    if credentials is None or len(credentials.credentials) != 43 or not credentials.credentials.isascii():
        raise denied()
    return digest(credentials.credentials)


@router.post("/vehiculos/{vehicle}/armado")
async def arm(vehicle: Id, data: LeaseRequest, credentials: LeaseCredential, db: Database, request: Request):
    if vehicle != VEHICLE:
        raise missing()
    ws = request.app.state.websocket_manager
    key = lease_key(credentials)
    started = time.monotonic()
    channel = ws.physical
    bound = channel.connection is not None and data.permiso_control is not None
    revision = None if bound else await run_in_threadpool(check_buyer, db, key, vehicle)
    connected = key in ws.controllers
    token = await channel.claim(key, data.permiso_control, revision) if ws.dispatch and connected else None
    elapsed = int((time.monotonic() - started) * 1000)
    if not token or not data.permiso_control or elapsed >= 500:
        reason = "ok"
        if not token:
            if not ws.dispatch:
                reason = "dispatch_inhibited"
            elif not connected:
                reason = "buyer_socket_missing"
            else:
                reason = (channel.owner_status(key, data.permiso_control) if data.permiso_control
                          else channel.lease_status())
                if reason == "ok":
                    reason = "claim_refused"
        logger.warning("physical_turn transport=http operation=%s result=%s reason=%s elapsed_ms=%d",
                       "renew" if data.permiso_control else "acquire", "ok" if token else "refused", reason, elapsed)
    if not token:
        raise conflict("El dispositivo o el turno físico no están disponibles.")
    return {"permiso_control": token, "vigencia_ms": channel.remaining_ms(), "procesamiento_ms": elapsed}


@router.delete("/vehiculos/{vehicle}/armado", status_code=204)
async def disarm(vehicle: Id, data: LeaseRequest, credentials: LeaseCredential, request: Request):
    if vehicle != VEHICLE:
        raise missing()
    await request.app.state.websocket_manager.physical.release(lease_key(credentials), data.permiso_control)
    return Response(status_code=204)


def allowed_command(cursor, key, vehicle, command_id, *, lock=False, check_original=True):
    actor, row = authorized_unit(cursor, key, vehicle, lock=lock)
    if not row["activo"] or not row["modelo_activo"]:
        raise conflict("Unidad inactiva.")
    commands = command_catalog(cursor, row, actor.role)
    command = next((item for item in commands.values() if item["id_comando"] == command_id), None)
    if not command:
        raise missing()
    if vehicle != VEHICLE and check_original and command["codigo"] == 64 and not permits_original(commands):
        raise conflict("DEMO original requiere todos los comandos del modelo habilitados y activos en la unidad.")
    return actor, command


def command_code(db, key, vehicle, command_id):
    with db.transaction(read_only=True) as connection, connection.cursor() as cursor:
        _, command = allowed_command(cursor, key, vehicle, command_id, check_original=False)
        return command["codigo"]


@router.get("/vehiculos")
def my_vehicles(actor: Actor, db: Database):
    with db.transaction(read_only=True) as connection, connection.cursor() as cursor:
        if actor.role == "invitado":
            _, row = authorized_unit(cursor, actor.key, actor.vehicle)
            return [{"id_vehiculo": actor.vehicle, "nombre": row["nombre"]}]
        return all_rows(cursor, """
            SELECT u.vehiculo AS id_vehiculo,v.nombre FROM iot_unidad u
            JOIN vehiculos v ON v.id_vehiculo=u.vehiculo WHERE u.propietario=%s AND u.estado='vendida'
            ORDER BY u.vehiculo
        """, (actor.user,))


@router.get("/vehiculos/{vehicle}", response_model=VehicleResponse)
def get_vehicle(vehicle: Id, actor: Actor, db: Database):
    with db.transaction(read_only=True) as connection, connection.cursor() as cursor:
        current, row = authorized_unit(cursor, actor.key, vehicle)
        result = VehicleRepository(StoredProcedureExecutor(connection)).get(vehicle)
        if current.role == "invitado":
            return {"id_vehiculo": vehicle, "nombre": row["nombre"], "activo": row["activo"], "modelo": None,
                    "descripcion": None, "microcontrolador": None, "fecha_registro": None}
        return result


@router.get("/vehiculos/{vehicle}/comandos", response_model=list[CommandResponse])
def get_commands(vehicle: Id, actor: Actor, db: Database, request: Request):
    with db.transaction(read_only=True) as connection, connection.cursor() as cursor:
        current, row = authorized_unit(cursor, actor.key, vehicle)
        if not (row["activo"] and row["modelo_activo"]):
            return []
        commands = command_catalog(cursor, row, current.role)
        status = request.app.state.websocket_manager.dispatch_status(vehicle)
        original_ready = original_available(vehicle, status, commands)
        return [command for code, command in commands.items() if code != 64 or original_ready]


def original_available(vehicle, status, commands):
    if vehicle == VEHICLE:
        return 64 in commands and (status["demo_original"] or status["estado"] == "inhibido")
    return status["demo_original"] and permits_original(commands)


@router.get("/vehiculos/{vehicle}/despacho")
def dispatch_status(vehicle: Id, actor: Actor, db: Database, request: Request):
    status = request.app.state.websocket_manager.dispatch_status(vehicle)
    with db.transaction(read_only=True) as connection, connection.cursor() as cursor:
        current, row = authorized_unit(cursor, actor.key, vehicle)
        commands = command_catalog(cursor, row, current.role) if (
            current.role == "usuario" and row["activo"] and row["modelo_activo"]
        ) else {}
        original_ready = original_available(vehicle, status, commands)
        status["demo_original"] = status["demo_original"] and original_ready
        status["demo_original_logica"] = vehicle == VEHICLE and status["estado"] == "inhibido" and original_ready
        if current.role == "usuario":
            status["revision_comandos"] = ",".join(
                str(command["id_comando"]) for code, command in commands.items()
                if code != 64 or original_ready
            )
    return status


def state(connection, vehicle, actor):
    if actor.role == "invitado":
        return None
    result = StateRepository(StoredProcedureExecutor(connection)).get(vehicle)
    return result.model_copy(update={"conectado": False}) if result else None


@router.get("/vehiculos/{vehicle}/estado", response_model=StateResponse | None)
def get_state(vehicle: Id, actor: Actor, db: Database):
    with db.transaction(read_only=True) as connection, connection.cursor() as cursor:
        current, _row = authorized_unit(cursor, actor.key, vehicle)
        return state(connection, vehicle, current)


@router.get("/vehiculos/{vehicle}/historial", response_model=list[HistoryResponse])
def history(vehicle: Id, actor: Actor, db: Database):
    with db.transaction(read_only=True) as connection, connection.cursor() as cursor:
        current, row = authorized_unit(cursor, actor.key, vehicle)
        if current.role == "invitado":
            return []
        return all_rows(cursor, """
            SELECT h.id_historial,h.id_vehiculo,c.nombre AS comando,c.codigo,h.fecha_hora,h.origen
            FROM historial_comandos h LEFT JOIN comandos c ON h.id_comando=c.id_comando AND c.id_vehiculo=h.id_vehiculo
            WHERE h.id_vehiculo=%s AND h.id_historial>%s AND h.origen NOT IN ('DEMO','INVITADO')
            ORDER BY h.fecha_hora DESC,h.id_historial DESC LIMIT 10
        """, (vehicle, row["historial_desde"]))


def save_movement(db, key, vehicle, command_id, demos_active):
    with db.transaction() as connection, connection.cursor() as cursor:
        actor, command = allowed_command(cursor, key, vehicle, command_id, lock=True)
        if demos_active and command["codigo"] != 0:
            raise conflict("Hay una DEMO activa. Pulsa DETENER.")
        executor = StoredProcedureExecutor(connection)
        repository = StateRepository(executor)
        repository.update(vehicle, command_id, False)
        cursor.execute("INSERT INTO historial_comandos(id_vehiculo,id_comando,origen) VALUES(%s,%s,%s)",
                       (vehicle, command_id, "INVITADO" if actor.role == "invitado" else "API"))
        written = repository.get(vehicle)
        audit(cursor, "movimiento", user=actor.user, vehicle=vehicle)
        return MovementResponse(resultado="ok", id_vehiculo=vehicle, id_comando=command_id,
                                comando=written.comando, codigo=written.codigo, conectado=False,
                                fecha_actualizacion=written.fecha_actualizacion, origen="API")


@router.post("/vehiculos/{vehicle}/movimientos", response_model=MovementResponse)
async def move(vehicle: Id, data: PhysicalMovementRequest, actor: Actor, db: Database, request: Request):
    app = request.app.state
    physical = app.websocket_manager.physical
    physical_mode = vehicle == VEHICLE and app.websocket_manager.dispatch
    def authorized():
        return physical.owns(actor.key, data.permiso_control)
    if physical_mode and authorized() and (await run_in_threadpool(command_code, db, actor.key, vehicle, data.id_comando)) == 0:
        await physical.emit("s")
    async with app.platform_lock:
        code = await run_in_threadpool(command_code, db, actor.key, vehicle, data.id_comando)
        dispatch = app.websocket_manager.dispatch_status(vehicle)
        hold = None
        if physical_mode:
            if code != 0 and not authorized():
                logger.warning("physical_turn transport=http operation=move result=%s",
                               physical.owner_status(actor.key, data.permiso_control))
                raise conflict("Se requiere un turno físico vigente.")
            hold = duration(code, data.duracion_ms, data.modalidad, allow_original=dispatch["demo_original"])
            if hold is None:
                raise conflict("La orden o su duración quedan fuera del control físico autorizado.")
        elif code in DIRECTIONS and data.duracion_ms is not None:
            hold = duration(code, data.duracion_ms, data.modalidad)
            if hold is None:
                raise conflict("La duración queda fuera del límite de la modalidad.")
        if dispatch["demo_original_pendiente"] and code not in (0, 128):
            raise conflict("Espera el fin de la DEMO original o solicita su cancelación.")
        if code == 64 and not dispatch["demo_original"]:
            if vehicle != VEHICLE or app.websocket_manager.dispatch or data.duracion_ms not in (None, Q6_PULSE_MS):
                raise conflict("DEMO original requiere despacho autorizado y firmware compatible conectado.")
            hold = Q6_PULSE_MS
        if code == 0 and app.demo_execution_manager.is_active(vehicle):
            await app.demo_execution_manager.cancel_vehicle(vehicle)
        response = await run_in_threadpool(save_movement, db, actor.key, vehicle, data.id_comando,
                                           app.demo_execution_manager.is_active(vehicle))
        if physical_mode:
            event = MovementEvent.from_movement(response).model_dump(mode="json")
            event.update(duracion_ms=hold, _authorized=authorized)
            await app.websocket_manager.broadcast(vehicle, event)
        elif hold is not None:
            event = MovementEvent.from_movement(response).model_dump(mode="json")
            event["duracion_ms"] = hold
            try:
                await app.websocket_manager.broadcast(vehicle, event)
            except Exception:
                logger.warning("No fue posible notificar por WebSocket la orden registrada.")
        else:
            await MovementEventPublisher(app.websocket_manager).publish(response)
        return response


@router.get("/vehiculos/{vehicle}/demos", response_model=list[DemoResponse])
def available_demos(vehicle: Id, actor: Actor, db: Database):
    with db.transaction(read_only=True) as connection, connection.cursor() as cursor:
        current, row = authorized_unit(cursor, actor.key, vehicle)
        if current.role != "usuario":
            return []
        return [dict(id_demo=item["id"], id_vehiculo=vehicle, nombre=item["nombre"],
                     descripcion=item["descripcion"], activo=item["activo"])
                for item in descriptions(cursor, row["modelo"], vehicle, current.user, row["version"])]


@router.get("/vehiculos/{vehicle}/demos/{demo}/movimientos", response_model=list[DemoMovementResponse])
def demo_steps(vehicle: Id, demo: Id, actor: Actor, db: Database):
    with db.transaction(read_only=True) as connection, connection.cursor() as cursor:
        current, row = authorized_unit(cursor, actor.key, vehicle)
        demo_entry(cursor, row, current, demo)
        return operational_steps(cursor, row, demo)


def verify_demo(db, actor, vehicle, demo, action, original_pending=False):
    with db.transaction() as connection, connection.cursor() as cursor:
        current, row = authorized_unit(cursor, actor.key, vehicle, lock=True)
        if current.role != "usuario":
            raise missing()
        if action == "demo_inicio":
            if original_pending:
                raise conflict("Antes de iniciar una secuencia, interrumpe la DEMO original con CLAXON.")
            demo_entry(cursor, row, current, demo)
        audit(cursor, action, user=actor.user, vehicle=vehicle)


@router.post("/vehiculos/{vehicle}/demos/{demo}/ejecutar", response_model=DemoExecutionResponse, status_code=202)
async def start_demo(vehicle: Id, demo: Id, actor: Actor, db: Database, request: Request,
                     data: LeaseRequest | None = None):
    app = request.app.state
    async with app.platform_lock:
        pending = app.websocket_manager.dispatch_status(vehicle)["demo_original_pendiente"]
        await run_in_threadpool(verify_demo, db, actor, vehicle, demo, "demo_inicio", pending)
        physical = app.websocket_manager.physical
        if vehicle != VEHICLE or not app.websocket_manager.dispatch:
            return await app.demo_execution_manager.start(vehicle, demo, AuthorizedDemo(db, actor))
        proof = (actor.key, data.permiso_control if data else None)
        if not physical.owns(*proof):
            raise conflict("Se requiere un turno físico vigente.")
        if app.demo_execution_manager.is_active(vehicle):
            raise conflict("Ya existe una DEMO activa o el servicio se está cerrando.")
        physical.demo_lease = (*proof, demo)
        try:
            return await app.demo_execution_manager.start(vehicle, demo, AuthorizedDemo(db, actor, lambda: physical.owns(*proof)))
        except BaseException:
            physical.demo_lease = None
            raise


@router.post("/vehiculos/{vehicle}/demos/{demo}/cancelar", response_model=DemoExecutionResponse)
async def cancel_demo(vehicle: Id, demo: Id, actor: Actor, db: Database, request: Request):
    app = request.app.state
    async with app.platform_lock:
        await run_in_threadpool(verify_demo, db, actor, vehicle, demo, "demo_cancelacion_solicitada")
        return await app.demo_execution_manager.cancel(vehicle, demo)
