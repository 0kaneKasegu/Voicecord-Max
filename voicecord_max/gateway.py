"""A small Discord Gateway client for a user session: heartbeat, resume and reconnect."""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import random
from collections.abc import Awaitable, Callable
from typing import Any

import aiohttp
from yarl import URL

from .config import Secret, Tuning
from .identity import API_VERSION, GATEWAY_PROPERTIES
from .logging_setup import event
from .models import ConnectionStats
from .utils import Backoff

log = logging.getLogger(__name__)

OP_DISPATCH = 0
OP_HEARTBEAT = 1
OP_IDENTIFY = 2
OP_PRESENCE_UPDATE = 3
OP_VOICE_STATE_UPDATE = 4
OP_RESUME = 6
OP_RECONNECT = 7
OP_INVALID_SESSION = 9
OP_HELLO = 10
OP_HEARTBEAT_ACK = 11

#: The first payload of an account that is in many servers can be very large.
_MAX_MESSAGE_SIZE = 128 * 1024 * 1024
#: Any close code except 1000/1001 keeps the session resumable on Discord's side.
_RECONNECT_CLOSE_CODE = 4000

_FATAL_CLOSE_CODES = {
    4004: "Discord rejected the token (authentication failed)",
    4010: "invalid shard",
    4011: "sharding required",
    4012: "invalid API version",
    4013: "invalid intents",
    4014: "disallowed intents",
}
_FRESH_SESSION_CLOSE_CODES = frozenset({4003, 4005, 4007, 4009})

DispatchHandler = Callable[[str, Any], Awaitable[None]]


class GatewayError(Exception):
    """A recoverable problem with the connection."""


class GatewayFatalError(GatewayError):
    """Reconnecting cannot help; the application should stop."""


class AuthenticationError(GatewayFatalError):
    """Discord rejected the token."""


class GatewayClient:
    """Keeps one logical gateway session alive across reconnects.

    Events are queued by the receive loop and handled one at a time, in order, by a separate
    task, so a slow handler can never delay heartbeats.
    """

    def __init__(
        self,
        *,
        session: aiohttp.ClientSession,
        token: Secret,
        url: str,
        presence: Callable[[], dict[str, Any]],
        dispatch: DispatchHandler,
        accept: Callable[[str, Any], bool] | None = None,
        tuning: Tuning | None = None,
        stats: ConnectionStats | None = None,
    ) -> None:
        self._session = session
        self._token = token
        self._url = url
        self._presence = presence
        self._dispatch = dispatch
        self._accept = accept
        self._tuning = tuning or Tuning()
        self.stats = stats if stats is not None else ConnectionStats()

        self.session_id: str | None = None
        self.user_id: str | None = None
        self.latency: float | None = None
        #: Set while a session is established (READY/RESUMED seen, connection open).
        self.ready = asyncio.Event()

        self._seq: int | None = None
        self._resume_url: str | None = None
        self._ws: aiohttp.ClientWebSocketResponse | None = None
        self._send_lock = asyncio.Lock()
        self._events: asyncio.Queue[tuple[str, Any]] = asyncio.Queue()
        self._closing = False
        self._healthy = False
        self._ack_received = True
        self._heartbeat_sent_at = 0.0
        self._last_identify: float | None = None

    # -- public API ----------------------------------------------------------------------------

    async def run(self) -> None:
        """Connect and stay connected until ``close()``; raises on unrecoverable errors."""
        consumer = asyncio.create_task(self._consume(), name="gateway-dispatch")
        try:
            await self._connect_loop()
        finally:
            consumer.cancel()
            await asyncio.gather(consumer, return_exceptions=True)

    async def send(self, op: int, data: Any) -> bool:
        """Send one payload. Returns ``False`` (instead of raising) if not connected."""
        ws = self._ws
        if ws is None or ws.closed:
            return False
        try:
            async with self._send_lock:
                await ws.send_str(json.dumps({"op": op, "d": data}, separators=(",", ":")))
        except (aiohttp.ClientError, ConnectionResetError, RuntimeError) as exc:
            log.debug("Could not send opcode %s: %s", op, type(exc).__name__)
            return False
        return True

    async def close(self) -> None:
        """Stop reconnecting and end the session (which also removes us from voice)."""
        self._closing = True
        ws = self._ws
        if ws is not None and not ws.closed:
            with contextlib.suppress(Exception):
                await ws.close(code=1000)

    # -- connection loop -----------------------------------------------------------------------

    async def _connect_loop(self) -> None:
        backoff = Backoff(self._tuning.reconnect_backoff_base, self._tuning.reconnect_backoff_max)
        while not self._closing:
            resume = self._can_resume()
            if not resume:
                await self._respect_identify_spacing()
            base = self._resume_url if resume and self._resume_url else self._url
            self._healthy = False
            close_code: int | None = None
            try:
                close_code = await self._serve(self._build_url(base), resume)
            except GatewayFatalError:
                raise
            except (aiohttp.ClientError, GatewayError, TimeoutError, OSError) as exc:
                log.warning("Gateway connection failed: %s: %s", type(exc).__name__, exc)
            finally:
                self.ready.clear()
                self._ws = None
            if self._closing:
                return
            self._interpret_close(close_code)
            if self._healthy:
                backoff.reset()
            delay = backoff.next()
            self.stats.gateway_reconnects += 1
            log.info(
                "Gateway disconnected (close code %s); reconnecting in %.1fs (%s)",
                close_code,
                delay,
                "resuming" if self._can_resume() else "new session",
                extra=event(
                    "\U0001f504 Reconnecting to Discord",
                    "info",
                    fields=self.stats.gateway_fields(),
                ),
            )
            await asyncio.sleep(delay)

    async def _serve(self, url: str, resume: bool) -> int | None:
        async with self._session.ws_connect(
            url, max_msg_size=_MAX_MESSAGE_SIZE, heartbeat=None
        ) as ws:
            self._ws = ws
            self._ack_received = True
            interval = await self._receive_hello(ws)
            heartbeat = asyncio.create_task(
                self._heartbeat_loop(ws, interval), name="gateway-heartbeat"
            )
            try:
                if resume:
                    await self._resume()
                else:
                    await self._identify()
                async for message in ws:
                    if message.type is aiohttp.WSMsgType.TEXT:
                        await self._handle_payload(ws, message.data)
                    elif message.type is aiohttp.WSMsgType.ERROR:
                        raise GatewayError(f"websocket error: {ws.exception()}")
            finally:
                heartbeat.cancel()
                await asyncio.gather(heartbeat, return_exceptions=True)
        return ws.close_code

    async def _receive_hello(self, ws: aiohttp.ClientWebSocketResponse) -> float:
        message = await asyncio.wait_for(ws.receive(), self._tuning.hello_timeout)
        if message.type is not aiohttp.WSMsgType.TEXT:
            raise GatewayError(f"expected HELLO, got {message.type.name}")
        payload = json.loads(message.data)
        if payload.get("op") != OP_HELLO:
            raise GatewayError("expected HELLO as the first payload")
        return float(payload["d"]["heartbeat_interval"]) / 1000.0

    def _interpret_close(self, code: int | None) -> None:
        if code in _FATAL_CLOSE_CODES:
            reason = _FATAL_CLOSE_CODES[code]
            if code == 4004:
                raise AuthenticationError(reason)
            raise GatewayFatalError(f"{reason} (close code {code})")
        if code in _FRESH_SESSION_CLOSE_CODES:
            self._reset_session()

    # -- heartbeat -----------------------------------------------------------------------------

    async def _heartbeat_loop(self, ws: aiohttp.ClientWebSocketResponse, interval: float) -> None:
        await asyncio.sleep(interval * random.random())  # jitter the first beat, per the docs
        while True:
            if not self._ack_received:
                log.warning("Gateway heartbeat was not acknowledged; reconnecting")
                with contextlib.suppress(Exception):
                    await ws.close(code=_RECONNECT_CLOSE_CODE)
                return
            self._ack_received = False
            await self._send_heartbeat()
            await asyncio.sleep(interval)

    async def _send_heartbeat(self) -> None:
        self._heartbeat_sent_at = asyncio.get_running_loop().time()
        await self.send(OP_HEARTBEAT, self._seq)

    # -- handshake -----------------------------------------------------------------------------

    async def _identify(self) -> None:
        self._last_identify = asyncio.get_running_loop().time()
        await self.send(
            OP_IDENTIFY,
            {
                "token": self._token.reveal(),
                "properties": GATEWAY_PROPERTIES,
                "presence": self._presence(),
                "compress": False,
            },
        )

    async def _resume(self) -> None:
        await self.send(
            OP_RESUME,
            {"token": self._token.reveal(), "session_id": self.session_id, "seq": self._seq},
        )

    async def _respect_identify_spacing(self) -> None:
        """Discord allows one IDENTIFY every few seconds; never hammer it."""
        if self._last_identify is None:
            return
        due = self._last_identify + self._tuning.identify_min_interval
        wait = due - asyncio.get_running_loop().time()
        if wait > 0:
            await asyncio.sleep(wait)

    # -- receiving -----------------------------------------------------------------------------

    async def _handle_payload(self, ws: aiohttp.ClientWebSocketResponse, raw: str) -> None:
        try:
            payload = json.loads(raw)
        except ValueError:
            log.debug("Ignoring a gateway frame that is not JSON")
            return
        op = payload.get("op")
        if op == OP_DISPATCH:
            seq = payload.get("s")
            if isinstance(seq, int):
                self._seq = seq
            self._handle_dispatch(str(payload.get("t")), payload.get("d"))
        elif op == OP_HEARTBEAT:
            await self._send_heartbeat()
        elif op == OP_HEARTBEAT_ACK:
            self._ack_received = True
            self.latency = asyncio.get_running_loop().time() - self._heartbeat_sent_at
        elif op == OP_RECONNECT:
            log.info("Discord asked us to reconnect")
            await ws.close(code=_RECONNECT_CLOSE_CODE)
        elif op == OP_INVALID_SESSION:
            resumable = bool(payload.get("d"))
            log.warning("Discord invalidated the session (resumable=%s)", resumable)
            if not resumable:
                self._reset_session()
            low, high = self._tuning.invalid_session_delay
            await asyncio.sleep(random.uniform(low, high))
            await ws.close(code=_RECONNECT_CLOSE_CODE)

    def _handle_dispatch(self, name: str, data: Any) -> None:
        if name == "READY" and isinstance(data, dict):
            self.session_id = data.get("session_id")
            self._resume_url = data.get("resume_gateway_url")
            user = data.get("user")
            if isinstance(user, dict) and user.get("id"):
                self.user_id = str(user["id"])
            self._session_established("READY")
        elif name == "RESUMED":
            self._session_established("RESUMED")
        if self._accept is None or self._accept(name, data):
            self._events.put_nowait((name, data))

    def _session_established(self, how: str) -> None:
        self._healthy = True
        self.ready.set()
        log.info("Gateway session %s", "resumed" if how == "RESUMED" else "ready")

    async def _consume(self) -> None:
        while True:
            name, data = await self._events.get()
            try:
                await self._dispatch(name, data)
            except Exception:
                log.exception("Unhandled error while handling %s", name)

    # -- helpers -------------------------------------------------------------------------------

    def _can_resume(self) -> bool:
        return self.session_id is not None and self._seq is not None

    def _reset_session(self) -> None:
        self.session_id = None
        self._seq = None
        self._resume_url = None

    @staticmethod
    def _build_url(base: str) -> str:
        return str(URL(base).with_query(v=API_VERSION, encoding="json"))
