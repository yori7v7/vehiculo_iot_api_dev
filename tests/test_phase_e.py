import asyncio
import time
from types import SimpleNamespace

import pytest

from app.platform43.operations import PhysicalMovementRequest, original_available
from app.platform43.physical_e import Peer, PhysicalChannel, duration, signature
from app.platform43.sockets import PlatformEvents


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
