import asyncio
import os
import time
from types import SimpleNamespace

import pytest

from app.platform43.operations import PhysicalMovementRequest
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


def test_original_requires_current_supervision(monkeypatch, tmp_path):
    approval = tmp_path / "dispatch.q6.supervised"
    monkeypatch.setattr(sockets, "ORIGINAL_APPROVAL", approval)
    events = PlatformEvents(dispatch=True, device_connections=True)
    assert not events.original_allowed()
    approval.touch()
    assert events.original_allowed()
    assert not PlatformEvents(dispatch=False, device_connections=True).original_allowed()
    past = time.time() - sockets.ORIGINAL_WINDOW_S - 1
    os.utime(approval, (past, past))
    assert not events.original_allowed()


def test_original_loses_supervision_and_sends_signed_stop():
    async def exercise():
        class Loopback(Socket):
            def __init__(self):
                super().__init__()
                self.received = asyncio.Queue()

            async def send_json(self, data):
                await super().send_json(data)
                kind, nonce, seq, event, code, *_ = data["p"].split("|")
                assert data["mac"] == signature(peer.key, data["p"])
                text = f"a|{nonce}|{seq}|{event}|{code}|ok"
                await self.received.put({"p": text, "mac": signature(peer.key, text)})

            async def receive_json(self):
                return await self.received.get()

        peer = Peer(Loopback(), b"synthetic-credential", lambda: None, original=True)
        stopped = asyncio.Event()

        async def report(phase, frame):
            if phase == "ack_dispositivo" and frame.code == 0:
                stopped.set()

        channel = PhysicalChannel(report)
        channel.peer = peer
        supervised = True
        maintain = asyncio.create_task(channel.maintain(peer, lambda: True, lambda: supervised))
        try:
            async with asyncio.timeout(2):
                while not channel.ready():
                    await asyncio.sleep(0)
                assert await channel.claim(b"buyer", None)
                await channel.emit("m", 64, 300, "e" * 32)
                supervised = False
                await stopped.wait()
        finally:
            maintain.cancel()
            await asyncio.gather(maintain, return_exceptions=True)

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
