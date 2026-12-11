import asyncio
import json
import time
from threading import Event
from types import SimpleNamespace

import pytest

from app.platform43.operations import PhysicalMovementRequest, original_available
from app.platform43.physical_e import Peer, PhysicalChannel, duration, signature
from app.platform43.sockets import PlatformEvents
from app.platform43 import sockets


class Socket:
    def __init__(self):
        self.sent = []
        self.closed = False

    async def send_json(self, data):
        self.sent.append(data)

    async def close(self, code):
        self.closed = True


def ack(peer, frame, state="ok", key=None):
    text = f"a|{peer.nonce}|{frame.seq}|{frame.event}|{frame.code}|{state}"
    return {"p": text, "mac": signature(key or peer.key, text)}


def test_protocol_verified_initial_stop_and_forgery_replay():
    async def exercise():
        socket = Socket()
        peer = Peer(socket, b"synthetic-credential", lambda: None)
        frame = await peer.send("n")
        text = socket.sent[0]["p"]
        assert text.split("|")[:6] == ["n", peer.nonce, "1", frame.event, "0", "0"]
        assert signature(peer.key, text) == socket.sent[0]["mac"]
        with pytest.raises(ValueError):
            peer.accept(ack(peer, frame, key=b"different"))
        assert not peer.ready
        peer.accept(ack(peer, frame))
        assert peer.ready
        with pytest.raises(ValueError):
            peer.accept(ack(peer, frame))
        new_peer = Peer(Socket(), peer.key, lambda: None)
        await new_peer.send("n", event=frame.event)
        with pytest.raises(ValueError):
            new_peer.accept(ack(peer, frame))
    asyncio.run(exercise())


def test_physical_lease_exclusive_expiry_and_no_unsigned_delivery():
    async def exercise():
        events = PlatformEvents(dispatch=True, device_connections=True)
        peer = Peer(Socket(), b"synthetic-credential", lambda: None)
        events.physical.peer = peer
        assert events.dispatch_status(1)["estado"] == "sin_dispositivo"
        assert await events.physical.claim(b"buyer", None) is None
        peer.accept(ack(peer, await peer.send("n")))
        assert events.dispatch_status(1)["estado"] == "disponible_con_ack"
        lease = await events.physical.claim(b"buyer", None)
        assert await events.physical.claim(b"other", None) is None
        assert not events.physical.owns(b"other", lease)
        assert not events.dispatch_status(1)["demo_original"]
        obj = {"tipo_evento": "movimiento", "codigo": 1, "duracion_ms": 5000, "id_evento": "a" * 32}
        before = len(peer.socket.sent)
        await events.to_device(1, obj)
        assert len(peer.socket.sent) == before
        await events.to_device(1, {**obj, "_authorized": lambda: events.physical.owns(b"buyer", lease)})
        assert "|1|5000|" in peer.socket.sent[-1]["p"]
        events.physical.lease = (b"buyer", lease, time.monotonic() - 1)
        assert await events.physical.claim(b"buyer", lease) is None
        await events.to_device(1, obj)
        assert len(peer.socket.sent) == before + 1
        await events.physical.revoke()
        assert peer.socket.sent[-1]["p"].startswith("n|")
        await events.physical.disconnect(peer)
        assert not events.physical.owns(b"buyer", lease)
        assert events.dispatch_status(1)["estado"] == "sin_dispositivo"
    asyncio.run(exercise())


def test_inhibited_mode_preserves_sql_publications_without_gpio():
    async def exercise():
        events = PlatformEvents(dispatch=False, device_connections=True)
        peer = Peer(Socket(), b"synthetic-credential", lambda: None)
        events.physical.peer = peer
        peer.accept(ack(peer, await peer.send("n")))
        state = events.dispatch_status(1)
        assert state["estado"] == "inhibido" and state["dispositivo_listo"]
        result = await events.to_device(1, {"tipo_evento": "movimiento", "id_evento": "b" * 32, "codigo": 8})
        assert result == "inhibido"
        assert len(peer.socket.sent) == 1
    asyncio.run(exercise())


def test_durations_on_old_and_signed_contract():
    assert PhysicalMovementRequest(id_comando=99).duracion_ms is None
    assert duration(1, None, "manual") is None
    for source in ("manual", "gestos", "sensores"):
        assert duration(5, 5000, source) == 5000
        assert duration(5, 5001, source) is None
    assert duration(10, 10000, "voz") == 10000
    assert duration(10, 10001, "voz") is None
    assert duration(128, 500, "sensores") == 300
    assert duration(0, 10000, "voz") == 0
    assert duration(64, 300, "voz") is None
    assert duration(64, 300, "voz", allow_original=True) == 300
    assert duration(64, 15000, "voz", allow_original=True) is None


def test_original_single_pulse_stop_and_capability():
    async def exercise():
        socket = Socket()
        peer = Peer(socket, b"synthetic-credential", lambda: None)
        assert await peer.send("m", 64, 300) is None
        assert not socket.sent
        peer = Peer(socket, b"synthetic-credential", lambda: None, original=True)
        peer.accept(ack(peer, await peer.send("n")))
        assert await peer.send("d", 64, 300) is None
        assert await peer.send("m", 64, 301) is None
        frame = await peer.send("m", 64, 300)
        peer.accept(ack(peer, frame))
        assert peer.original_active()
        assert await peer.send("m", 64, 300) is None
        assert await peer.send("m", 1, 500) is None
        stop = await peer.send("s")
        peer.accept(ack(peer, stop))
        assert 0 < peer.original_until - time.monotonic() <= .4
        assert len(socket.sent) == 3
    asyncio.run(exercise())


def test_original_availability_uses_effective_command_and_ready_dispatch():
    available = {"demo_original": True, "estado": "disponible_con_ack"}
    assert original_available(1, available, {0: {}, 64: {}})
    assert not original_available(1, available, {0: {}, 16: {}})
    assert not original_available(1, {**available, "demo_original": False}, {0: {}, 64: {}})
    assert not original_available(2, available, {0: {}, 64: {}})


def test_original_uses_regular_lease_and_sends_signed_stop_on_release():
    async def exercise():
        events = PlatformEvents(dispatch=True, device_connections=True)
        channel = events.physical
        socket = Socket()
        channel.peer = peer = Peer(socket, b"synthetic-credential", lambda: None, original=True)
        assert not events.dispatch_status(1)["demo_original"]
        peer.accept(ack(peer, await peer.send("n")))
        assert events.dispatch_status(1)["demo_original"]
        event = {"tipo_evento": "movimiento", "codigo": 64, "id_evento": "e" * 32, "duracion_ms": 300}
        await events.to_device(1, event)
        assert len(socket.sent) == 1
        permit = await channel.claim(b"buyer", None)
        event["_authorized"] = lambda: channel.owns(b"impostor", permit)
        await events.to_device(1, event)
        assert len(socket.sent) == 2
        event["_authorized"] = lambda: channel.owns(b"buyer", permit)
        await events.to_device(1, event)
        await events.to_device(1, {**event, "id_evento": "f" * 32})
        assert len(socket.sent) == 3
        assert "|64|300|" in socket.sent[-1]["p"]
        assert socket.sent[-1]["mac"] == signature(peer.key, socket.sent[-1]["p"])
        await channel.release(b"buyer", permit)
        assert socket.sent[-1]["p"].startswith("n|")

    asyncio.run(exercise())


def test_physical_lease_is_bound_to_browser_session_and_released_on_disconnect():
    async def exercise():
        events = PlatformEvents(dispatch=True, device_connections=True)
        events.physical.peer = peer = Peer(Socket(), b"synthetic-credential", lambda: None)
        peer.accept(ack(peer, await peer.send("n")))
        control, monitor = object(), object()
        events.controllers = {b"buyer": {control}, b"observer": {monitor}}
        lease = await events.physical.claim(b"buyer", None)
        await events.controller_lost(b"observer", monitor)
        assert events.physical.owns(b"buyer", lease)
        await events.controller_lost(b"buyer", control)
        assert not events.physical.owns(b"buyer", lease)
        assert peer.socket.sent[-1]["p"].startswith("n|")
    asyncio.run(exercise())


def test_owner_turn_renews_while_rds_checks_and_other_window_stays_passive(monkeypatch):
    started, allow_check = Event(), Event()
    revision = (1, (10, 20))
    calls = []

    def check(*args):
        calls.append(args)
        if len(calls) == 1:
            time.sleep(.22)
        else:
            started.set()
            allow_check.wait(2)
        return revision

    monkeypatch.setattr(sockets, "check_buyer", check)

    async def exercise():
        class Browser(Socket):
            def __init__(self):
                super().__init__()
                self.messages = asyncio.Queue()
                self.replies = asyncio.Queue()

            async def receive(self):
                return await self.messages.get()

            async def send_json(self, data):
                await self.replies.put(data)

            async def send(self, attempt, permit=None):
                await self.messages.put({"type": "websocket.receive", "text": json.dumps({
                    "tipo": "turno_renovar" if permit else "turno_adquirir",
                    "intento": attempt, "permiso_control": permit})})
                return await asyncio.wait_for(self.replies.get(), timeout=1)

        events = PlatformEvents(dispatch=True, device_connections=True)
        channel = events.physical
        channel.peer = peer = Peer(Socket(), b"synthetic-credential", lambda: None)
        peer.accept(ack(peer, await peer.send("n")))
        actor = SimpleNamespace(key=b"buyer")
        control = SimpleNamespace(socket=Browser(), actor=actor, vehicle=1, db=None, version=1)
        monitor = SimpleNamespace(socket=Browser(), actor=actor, vehicle=1, db=None, version=1)
        running = asyncio.create_task(sockets.maintain_buyer(control, events))
        try:
            acquired = await control.socket.send(1)
            assert acquired["resultado"] == "ok" and acquired["procesamiento_ms"] >= 210
            permit = acquired["permiso_control"]
            assert await asyncio.to_thread(started.wait, .8)
            proof = await control.socket.send(2, permit)
            assert proof["resultado"] == "ok" and proof["intento"] == 2
            assert proof["procesamiento_ms"] < 150
            assert await channel.claim(actor.key, permit, connection=monitor) is None
            await channel.release(actor.key, "x" * 43)
            assert channel.owns(actor.key, permit)
            channel.authorized_until = time.monotonic() - .1
            assert (await control.socket.send(3, permit))["resultado"] == "revocado"
        finally:
            allow_check.set()
            await control.socket.messages.put({"type": "websocket.disconnect"})
            await running

    asyncio.run(exercise())


def test_bound_control_disconnect_revokes_even_with_same_session_observing():
    async def exercise():
        events = PlatformEvents(dispatch=True, device_connections=True)
        channel = events.physical
        channel.peer = peer = Peer(Socket(), b"synthetic-credential", lambda: None)
        peer.accept(ack(peer, await peer.send("n")))
        control, monitor = object(), object()
        events.controllers = {b"buyer": {control, monitor}}
        permit = await channel.claim(b"buyer", None, (1, (10,)), connection=control,
                                     verified_at=time.monotonic(), acquire_id=1)
        await events.controller_lost(b"buyer", control)
        assert events.controllers[b"buyer"] == {monitor}
        assert not channel.owns(b"buyer", permit)
        assert peer.socket.sent[-1]["p"].startswith("n|")
    asyncio.run(exercise())


def test_delayed_device_validation_revokes_turn_without_reconnecting_or_rearming():
    completed = Event()

    def validate():
        if not completed.wait(3):
            raise TimeoutError()
        return time.monotonic()

    async def exercise():
        class Link(Socket):
            def __init__(self):
                super().__init__()
                self.incoming = asyncio.Queue()

            async def send_json(self, data):
                await super().send_json(data)
                fields = data["p"].split("|")
                reply = f"a|{fields[1]}|{fields[2]}|{fields[3]}|{fields[4]}|ok"
                await self.incoming.put({"p": reply, "mac": signature(peer.key, reply)})

            async def receive_json(self):
                return await self.incoming.get()

        events = PlatformEvents(dispatch=True, device_connections=True)
        channel = events.physical
        socket = Link()
        channel.peer = peer = Peer(socket, b"in-process-test-key", validate)
        peer.authorized_until = time.monotonic() + .4
        task = asyncio.create_task(channel.maintain(peer, lambda: True))
        try:
            while not peer.ready:
                await asyncio.sleep(.01)
            permit = await channel.claim(b"buyer", None)
            assert permit
            await asyncio.sleep(.75)
            assert channel.owner_status(b"buyer", permit) == "device_authorization_expired"
            assert channel.link_ready() and not socket.closed and not task.done()
            assert [message["p"].split("|")[0] for message in socket.sent][-2:] == ["n", "p"]
            assert await channel.claim(b"buyer", permit) is None
            completed.set()
            for _ in range(40):
                if channel.ready():
                    break
                await asyncio.sleep(.01)
            assert channel.ready() and not channel.owns(b"buyer", permit)
            assert await channel.claim(b"buyer", None)
        finally:
            completed.set()
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)

    asyncio.run(exercise())
