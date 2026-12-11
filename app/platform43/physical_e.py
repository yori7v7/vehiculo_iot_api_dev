"""Bounded control for the installed forklift. The existing WSS dispatcher owns it."""
import asyncio
import logging
import time
from dataclasses import dataclass
from hmac import compare_digest, digest
from secrets import token_hex, token_urlsafe
from uuid import uuid4

from starlette.concurrency import run_in_threadpool

from app.errors.database import DatabaseError

logger = logging.getLogger(__name__)

VEHICLE = 1
PROTOCOL = "iot43-e1"
Q6_PROTOCOL = "q6-claxon-v1"
Q6_PULSE_MS = 300
Q6_GUARD_S = 21
DIRECTIONS = frozenset((1, 2, 4, 5, 6, 8, 9, 10))
AUXILIARY = frozenset((16, 32, 128))
LEASE_S = 3.5
ACK_S = 1.5
DEVICE_AUTH_S = 2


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
        self.authorized_until = None
        self.pending = {}
        self.lock = asyncio.Lock()
        self.original = original
        self.original_until = 0.0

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
        self.connection = None
        self.acquire_id = None
        self.authorized_until = 0.0
        self.lease_lock = asyncio.Lock()

    def link_ready(self):
        return bool(self.peer and self.peer.ready and not self.peer.closed
                    and time.monotonic() - self.peer.last_ack <= ACK_S)

    def ready(self):
        return bool(self.link_ready() and (self.peer.authorized_until is None or
                    self.peer.authorized_until > time.monotonic()))

    def lease_status(self):
        now = time.monotonic()
        if not self.link_ready():
            return "device_ack_expired"
        if not self.ready():
            return "device_authorization_expired"
        if not self.lease:
            return "no_owner"
        if self.lease[2] <= now:
            return "lease_expired"
        if self.connection is not None and self.authorized_until <= now:
            return "buyer_authorization_expired"
        return "ok"

    def valid_lease(self):
        return self.lease_status() == "ok"

    def owner_status(self, actor, token):
        status = self.lease_status()
        if status != "ok":
            return status
        if self.lease[0] != actor:
            return "different_session"
        if not isinstance(token, str) or not token.isascii() or not compare_digest(self.lease[1], token):
            return "different_permit"
        return "ok"

    def owns(self, actor, token):
        return self.owner_status(actor, token) == "ok"

    def remaining_ms(self):
        if not self.valid_lease():
            return 0
        until = self.lease[2] if self.connection is None else min(self.lease[2], self.authorized_until)
        return max(0, int((until - time.monotonic()) * 1000))

    async def check_owner(self, connection, token, revision, started):
        async with self.lease_lock:
            if self.connection is not connection or not self.lease or self.lease[1] != token:
                return
            if revision != self.revision or not self.valid_lease() or started + LEASE_S <= time.monotonic():
                logger.warning("physical_turn operation=authorize result=%s",
                               "revision_changed" if revision != self.revision else "expired")
                await self.revoke()
            else:
                self.authorized_until = max(self.authorized_until, started + LEASE_S)

    async def claim(self, actor, token, revision=None, *, connection=None, verified_at=None, acquire_id=None):
        async with self.lease_lock:
            first = token is None
            if not self.ready():
                return None
            if token is not None:
                if not self.owns(actor, token):
                    return None
                if connection is not None and self.connection is not connection:
                    return None
                if revision is not None and revision != self.revision:
                    await self.revoke()
                    return None
            elif self.valid_lease():
                return self.lease[1] if (connection is not None and self.connection is connection and
                    self.lease[0] == actor and acquire_id == self.acquire_id) else None
            else:
                # Drop an expired lease and establish neutral before a new operator can act.
                if self.lease:
                    await self.revoke()
                if not self.ready():
                    return None
                if connection is not None and (verified_at is None or verified_at + LEASE_S <= time.monotonic()):
                    return None
                token = token_urlsafe(32)
                self.connection = connection
                self.acquire_id = acquire_id
                self.authorized_until = verified_at + LEASE_S if connection is not None else 0.0
            self.lease = (actor, token, time.monotonic() + LEASE_S)
            if first:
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
        ready = self.link_ready() if kind in ("n", "s") else self.ready()
        if not peer or not ready:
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
        self.connection = None
        self.acquire_id = None
        self.authorized_until = 0.0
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
            self.connection = None
            self.acquire_id = None
            self.authorized_until = 0.0
            self.peer = None
        try:
            await asyncio.wait_for(peer.socket.close(code=1008), .6)
        except (OSError, RuntimeError, TimeoutError):
            pass

    async def maintain(self, peer, enabled):
        await peer.send("n")
        reports = asyncio.Queue(maxsize=32)

        async def receive():
            while True:
                frame = peer.accept(await peer.socket.receive_json())
                if frame.kind in ("m", "d"):
                    try:
                        reports.put_nowait(frame)
                    except asyncio.QueueFull:
                        # A blocked observer must not stop reading signed device heartbeats.
                        pass

        async def report():
            while True:
                await self.report("ack_dispositivo", await reports.get())

        async def validate_device():
            while True:
                started = time.monotonic()
                try:
                    verified_at = await run_in_threadpool(peer.validate)
                except DatabaseError:
                    logger.warning("physical_turn operation=device_authorize result=database_error")
                else:
                    peer.authorized_until = verified_at + DEVICE_AUTH_S
                await asyncio.sleep(max(0, started + 1 - time.monotonic()))

        async def pulse():
            waiting_for_validation = False
            while True:
                await asyncio.sleep(.32)
                now = time.monotonic()
                if (now - peer.last_ack > ACK_S
                        or any(now - frame.sent > ACK_S for frame in peer.pending.values())):
                    logger.warning("physical_turn operation=heartbeat result=device_ack_expired")
                    raise TimeoutError("Canal sin ACK reciente.")
                awaiting = peer.authorized_until is not None and now >= peer.authorized_until
                if awaiting and not waiting_for_validation:
                    logger.warning("physical_turn operation=heartbeat result=device_authorization_expired")
                waiting_for_validation = awaiting
                async with self.lease_lock:
                    if self.lease and not self.valid_lease():
                        logger.warning("physical_turn operation=heartbeat result=%s", self.lease_status())
                        await self.revoke()
                    if peer.ready:
                        await peer.send("k" if enabled() and self.valid_lease() else "p")
        tasks = [asyncio.create_task(work()) for work in (receive, pulse, report, validate_device)]
        try:
            done, _ = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
            for task in done:
                task.result()
        finally:
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
