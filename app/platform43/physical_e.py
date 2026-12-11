"""Bounded control for the installed forklift. The existing WSS dispatcher owns it."""
import asyncio
import time
from dataclasses import dataclass
from hmac import compare_digest, digest
from secrets import token_hex, token_urlsafe
from uuid import uuid4

from starlette.concurrency import run_in_threadpool

VEHICLE = 1
PROTOCOL = "iot43-e1"
Q6_PROTOCOL = "q6-claxon-v1"
Q6_PULSE_MS = 300
Q6_GUARD_S = 21
DIRECTIONS = frozenset((1, 2, 4, 5, 6, 8, 9, 10))
AUXILIARY = frozenset((16, 32, 128))
LEASE_S = 3.5
ACK_S = 1.5


def signature(secret, text):
    return digest(secret, text.encode("ascii"), "sha256").hex()


def duration(code, millis, source, *, allow_original=False):
    if code in DIRECTIONS:
        if millis is None:
            return None
        if 100 <= millis <= (10000 if source == "voz" else 5000):
            return millis
    elif code in AUXILIARY and (millis is None or 1 <= millis <= 1000):
        return min(millis or 300, 300)
    elif code == 64 and allow_original and millis in (None, Q6_PULSE_MS):
        return Q6_PULSE_MS
    elif code == 0:
        return 0
    return None


@dataclass(frozen=True)
class Frame:
    seq: int
    event: str
    code: int
    millis: int
    kind: str
    sent: float


class Peer:
    def __init__(self, socket, key, validate, *, original=False):
        self.socket, self.key, self.validate = socket, key, validate
        self.nonce = token_hex(16)
        self.seq = 0
        self.ready = False
        self.closed = False
        self.last_ack = time.monotonic()
        self.pending = {}
        self.lock = asyncio.Lock()
        self.original = original
        self.original_until = 0.0
        self.original_stopping = False

    def original_active(self):
        return time.monotonic() < self.original_until

    async def send(self, kind, code=0, millis=0, event=None, allowed=None):
        async with self.lock:
            if allowed is not None and not allowed():
                return None
            if code == 64 and (not self.original or kind != "m" or millis != Q6_PULSE_MS):
                return None
            if self.original_active() and code not in (0, 128):
                return None
            if self.closed or len(self.pending) >= 16:
                raise RuntimeError("Canal de dispositivo sin acuses.")
            self.seq += 1
            frame = Frame(self.seq, event or uuid4().hex, code, millis, kind, time.monotonic())
            now = int(time.time() * 1000)
            text = f"{kind}|{self.nonce}|{frame.seq}|{frame.event}|{code}|{millis}|{now}|1500"
            self.pending[frame.seq] = frame
            if code == 64:
                self.original_until = frame.sent + Q6_GUARD_S
                self.original_stopping = False
            elif self.original_active() and (kind in ("s", "n", "p") or (kind == "m" and code in (0, 128))):
                self.original_stopping = True
            await asyncio.wait_for(self.socket.send_json({"p": text, "mac": signature(self.key, text)}), .6)
            return frame

    def accept(self, message):
        if not isinstance(message, dict) or set(message) != {"p", "mac"}:
            raise ValueError("Formato de ACK.")
        text, mac = message["p"], message["mac"]
        if (not isinstance(text, str) or not text.isascii() or len(text) > 120
                or not isinstance(mac, str) or not mac.isascii() or len(mac) != 64
                or not compare_digest(signature(self.key, text), mac)):
            raise ValueError("Firma de ACK.")
        kind, nonce, seq, event, code, state = text.split("|")
        frame = self.pending.get(int(seq))
        if (kind != "a" or nonce != self.nonce or frame is None or frame.event != event
                or str(frame.seq) != seq or str(frame.code) != code or state not in ("ok", "rechazado")
                or time.monotonic() - frame.sent > ACK_S):
            raise ValueError("ACK fuera de secuencia.")
        self.pending.pop(frame.seq)
        if state != "ok":
            raise ValueError("El dispositivo rechazó una trama.")
        self.last_ack = time.monotonic()
        if frame.seq == 1 and frame.kind == "n":
            self.ready = True
        if self.original_active() and (frame.kind in ("s", "n", "p") or
                                       (frame.kind == "m" and frame.code in (0, 128))):
            # The firmware starts cancellation with 30 ms neutral, then pulses CLAXON for 300 ms.
            self.original_until = min(self.original_until, self.last_ack + .4)
        return frame


class PhysicalChannel:
    def __init__(self, report):
        self.report = report
        self.peer = None
        self.lease = None
        self.demo_lease = None
        self.revision = None
        self.lease_lock = asyncio.Lock()

    def ready(self):
        return bool(self.peer and self.peer.ready and not self.peer.closed
                    and time.monotonic() - self.peer.last_ack <= ACK_S)

    def valid_lease(self):
        return bool(self.ready() and self.lease and self.lease[2] > time.monotonic())

    def owns(self, actor, token):
        return bool(self.valid_lease() and isinstance(token, str) and token.isascii()
                    and self.lease[0] == actor and compare_digest(self.lease[1], token))

    async def claim(self, actor, token, revision=None):
        async with self.lease_lock:
            first = token is None
            if not self.ready():
                return None
            if token is not None:
                if not self.owns(actor, token):
                    return None
                if revision != self.revision:
                    await self.revoke()
                    return None
            elif self.valid_lease():
                return None
            else:
                # Drop an expired lease and establish neutral before a new operator can act.
                if self.lease:
                    await self.revoke()
                if not self.ready():
                    return None
                token = token_urlsafe(32)
            self.lease = (actor, token, time.monotonic() + LEASE_S)
            self.revision = revision
            peer = self.peer
            if first and peer:
                try:
                    await peer.send("k")
                except (OSError, RuntimeError, TimeoutError):
                    await self.disconnect(peer)
                    return None
            if not self.owns(actor, token):
                return None
            return token

    async def emit(self, kind, code=0, millis=0, event=None, allowed=None):
        peer = self.peer
        if not peer or not self.ready():
            return
        try:
            frame = await peer.send(kind, code, millis, event, allowed)
            if frame and event:
                await self.report("despachado", frame)
        except (OSError, RuntimeError, TimeoutError):
            await self.disconnect(peer)

    async def revoke(self):
        self.lease = None
        self.demo_lease = None
        await self.emit("n")

    async def release(self, actor, token):
        async with self.lease_lock:
            if self.owns(actor, token):
                await self.revoke()

    async def disconnect(self, peer):
        peer.closed = True
        if self.peer is peer:
            self.lease = None
            self.demo_lease = None
            self.peer = None
        try:
            await asyncio.wait_for(peer.socket.close(code=1008), .6)
        except (OSError, RuntimeError, TimeoutError):
            pass

    async def maintain(self, peer, enabled, original_allowed=lambda: False):
        await peer.send("n")
        async def receive():
            while True:
                frame = peer.accept(await peer.socket.receive_json())
                if frame.kind in ("m", "d"):
                    await self.report("ack_dispositivo", frame)

        async def pulse():
            next_auth = time.monotonic()
            while True:
                await asyncio.sleep(.32)
                now = time.monotonic()
                if (now - peer.last_ack > ACK_S
                        or any(now - frame.sent > ACK_S for frame in peer.pending.values())):
                    raise TimeoutError("Canal sin ACK reciente.")
                if now >= next_auth:
                    await run_in_threadpool(peer.validate)
                    next_auth = now + 2
                async with self.lease_lock:
                    if self.lease and not self.valid_lease():
                        await self.revoke()
                    if peer.ready:
                        if peer.original_active() and not peer.original_stopping and not original_allowed():
                            await self.emit("m", 0, 0, uuid4().hex)
                        await peer.send("k" if enabled() and self.valid_lease() else "p")
        receiving = asyncio.create_task(receive())
        pulsing = asyncio.create_task(pulse())
        try:
            done, _ = await asyncio.wait((receiving, pulsing), return_when=asyncio.FIRST_COMPLETED)
            for task in done:
                task.result()
        finally:
            for task in (receiving, pulsing):
                task.cancel()
            await asyncio.gather(receiving, pulsing, return_exceptions=True)
