"""Wires the pieces together and runs them until the process is told to stop."""

from __future__ import annotations

import asyncio
import contextlib
import logging
import signal
import time
from collections.abc import Awaitable
from dataclasses import dataclass
from typing import Any, TypeVar

import aiohttp

from . import identity
from .afk import AfkManager
from .commands import CommandRouter
from .config import Settings
from .gateway import AuthenticationError, GatewayClient
from .logging_setup import WebhookHandler, attach_webhook, detach_webhook, event
from .models import ConnectionStats
from .presence import PresenceManager
from .redact import Redactor
from .rest import REST_ERRORS, DiscordREST, Forbidden, Unauthorized
from .store import AfkRecord, PersistedState, StateStore
from .throttle import ReplyThrottle
from .utils import Backoff, format_duration
from .voice import VoiceError, VoiceKeeper, lookup_channel
from .webhook import WebhookSink

log = logging.getLogger(__name__)

_T = TypeVar("_T")
EXIT_OK = 0
EXIT_ERROR = 1
EXIT_CONFIG = 2
EXIT_AUTH = 3

_STAGE_EVENTS = frozenset(
    {"STAGE_INSTANCE_CREATE", "STAGE_INSTANCE_UPDATE", "STAGE_INSTANCE_DELETE"}
)
_STRUCTURE_EVENTS = frozenset({"CHANNEL_UPDATE", "CHANNEL_DELETE", "GUILD_UPDATE", "GUILD_DELETE"})
_GATEWAY_STOP_TIMEOUT = 5.0
_ICON_STOP = "\U0001f6d1"
_ICON_RESTART = "\U0001f504"
_ICON_START = "\U0001f7e2"
_ICON_LOCK = "\U0001f512"


@dataclass(slots=True)
class _Runtime:
    """The live objects of one logged-in account."""

    gateway: GatewayClient
    voice: VoiceKeeper
    presence: PresenceManager
    afk: AfkManager
    commands: CommandRouter


class Application:
    def __init__(self, settings: Settings, redactor: Redactor) -> None:
        self._settings = settings
        self._redactor = redactor
        self._stop = asyncio.Event()  # ends the current run: a stop, or a restart
        self._quit = asyncio.Event()  # the program ends for good; never cleared
        self._restart = False
        self._stop_reason: str | None = None
        #: Counted since the program started, so a restart does not reset them.
        self._stats = ConnectionStats()
        #: The AFK reply caps and pauses, kept across a restart so that it is no way around them.
        self._throttle = ReplyThrottle(settings.afk)
        self._sink: WebhookSink | None = None

    # -- control -------------------------------------------------------------------------------

    def request_stop(self, reason: str | None = None) -> None:
        """Ask ``run()`` to shut down cleanly and the program to end (safe to call twice)."""
        self._restart = False  # a stop always wins over a restart
        if reason and self._stop_reason is None:
            self._stop_reason = reason
        self._quit.set()
        self._stop.set()

    def request_restart(self) -> None:
        """Ask ``run()`` to shut down cleanly and to be started again (see ``wait_for_restart``)."""
        if self._quit.is_set():
            return  # already stopping for good
        self._restart = True
        self._stop.set()

    @property
    def restarting(self) -> bool:
        """``True`` while a restart is pending and nothing has asked the program to end."""
        return self._restart and not self._quit.is_set()

    async def wait_for_restart(self) -> bool:
        """After ``run()`` returned: ``True`` if it must be run again, once the pause is over.

        The pause gives Discord time to drop the old session. A stop request, a Ctrl+C for
        example, ends the wait and wins over the restart.
        """
        if not self.restarting:
            return False
        with contextlib.suppress(TimeoutError):
            await asyncio.wait_for(self._quit.wait(), self._settings.tuning.restart_delay)
        if self._quit.is_set():
            return False
        self._restart = False
        self._stop.clear()
        return True

    def install_signal_handlers(self) -> None:
        """Stop cleanly on Ctrl+C and on ``SIGTERM`` (``docker stop``), on every platform."""
        loop = asyncio.get_running_loop()

        def on_signal(*_: object) -> None:
            with contextlib.suppress(RuntimeError):  # the loop has closed: already exiting
                loop.call_soon_threadsafe(self.request_stop)

        for sig in (signal.SIGINT, signal.SIGTERM):
            try:
                loop.add_signal_handler(sig, self.request_stop)
            except NotImplementedError:
                # Windows has no loop signal handlers; a plain handler still sees Ctrl+C.
                with contextlib.suppress(ValueError, OSError):
                    signal.signal(sig, on_signal)

    # -- running -------------------------------------------------------------------------------

    async def run(self) -> int:
        """Run until stopped or until something unrecoverable happens; returns the exit code."""
        timeout = aiohttp.ClientTimeout(total=None, sock_connect=15)
        async with aiohttp.ClientSession(timeout=timeout) as session:
            webhook = self._start_webhook(session)
            self._sink = webhook[0] if webhook is not None else None
            try:
                return await self._serve(session)
            finally:
                self._sink = None
                if webhook is not None:
                    sink, handler = webhook
                    await sink.stop()  # flush the last events (best effort)
                    detach_webhook(handler)

    def _start_webhook(
        self, session: aiohttp.ClientSession
    ) -> tuple[WebhookSink, WebhookHandler] | None:
        config = self._settings.webhook
        if not config.url:
            return None
        sink = WebhookSink(
            session,
            config.url,
            username=config.username,
            avatar_url=config.avatar_url,
            redactor=self._redactor,
            batch_window=self._settings.tuning.webhook_batch_window,
        )
        sink.start()
        return sink, attach_webhook(sink, config.level)

    async def _serve(self, session: aiohttp.ClientSession) -> int:
        settings = self._settings
        rest = DiscordREST(session, settings.token)
        try:
            user = await self._login(rest)
        except AuthenticationError as exc:
            return self._auth_failed(str(exc))
        if user is None:  # told to stop while waiting for Discord
            return EXIT_OK
        user_id = str(user["id"])
        account = str(user.get("global_name") or user.get("username") or user_id)
        if self._sink is not None:
            self._sink.set_owner(account)  # every webhook message from now on names the owner

        runtime = self._build(session, rest, user_id)
        runtime.presence.start()
        runtime.voice.start()
        tasks: dict[str, asyncio.Task[Any]] = {
            "gateway": asyncio.create_task(runtime.gateway.run(), name="gateway"),
            "voice": asyncio.create_task(runtime.voice.run(), name="voice-supervisor"),
            "stop": asyncio.create_task(self._stop.wait(), name="stop-request"),
        }
        log.info(
            "Logged in as %s\n%s",
            account,
            self._summary(runtime),
            extra=event(f"{_ICON_START} Voicecord Max started", "success"),
        )
        try:
            await asyncio.wait(tasks.values(), return_when=asyncio.FIRST_COMPLETED)
            # A crash while the account was meant to be in voice pings its owner.
            mention = user_id if runtime.voice.desired_channel_id is not None else None
            return self._exit_code(tasks["gateway"], tasks["voice"], mention)
        finally:
            if self.restarting:
                log.info(
                    "Restarting with a fresh connection to Discord",
                    extra=event(f"{_ICON_RESTART} Voicecord Max restarting", "info"),
                )
            else:
                reason = f" ({self._stop_reason})" if self._stop_reason else ""
                log.info(
                    "Stopping%s",
                    reason,
                    extra=event(f"{_ICON_STOP} Voicecord Max stopping", "info"),
                )
            await self._shutdown(runtime, tasks)

    def _build(self, session: aiohttp.ClientSession, rest: DiscordREST, user_id: str) -> _Runtime:
        settings = self._settings
        store = StateStore(settings.state_file, settings.fingerprint())

        channel_id = settings.voice.channel_id
        muted, deafened = settings.voice.self_mute, settings.voice.self_deaf
        rpc_enabled, auto_reply = settings.rpc.enabled, settings.afk.auto_reply
        afk_note: AfkRecord | None = None
        if (saved := store.load()) is not None:
            channel_id, muted, deafened = saved.channel_id, saved.self_mute, saved.self_deaf
            rpc_enabled, auto_reply, afk_note = saved.rpc_enabled, saved.auto_reply, saved.afk
            log.info("Restored the choices made with commands before the last restart")

        presence = PresenceManager(
            rest=rest,
            rpc=settings.rpc,
            rpc_enabled=rpc_enabled,
            debounce=settings.tuning.presence_debounce,
        )

        def accept(name: str, data: Any) -> bool:
            """Drop events we never use before they are queued (busy servers send thousands)."""
            if name in ("READY", "RESUMED"):
                return True
            if not isinstance(data, dict):
                return False
            if name == "VOICE_STATE_UPDATE":
                return str(data.get("user_id")) == user_id
            if name == "MESSAGE_CREATE":
                author = data.get("author")
                if isinstance(author, dict) and str(author.get("id")) == user_id:
                    return True  # a command, perhaps
                return afk.wants(data)  # a message that deserves an AFK reply
            if name == "GUILD_CREATE":
                return _has_own_voice_state(data, user_id)
            if name == "READY_SUPPLEMENTAL":
                guilds = data.get("guilds")
                return isinstance(guilds, list) and any(
                    isinstance(guild, dict) and _has_own_voice_state(guild, user_id)
                    for guild in guilds
                )
            return (
                name == "VOICE_CHANNEL_STATUS_UPDATE"
                or name in _STAGE_EVENTS
                or name in _STRUCTURE_EVENTS
            )

        async def dispatch(name: str, data: Any) -> None:
            if name == "READY":
                voice.on_new_session()
                _scan_guilds(voice, data)
                presence.refresh()
            elif name == "RESUMED":
                voice.on_resumed()
                presence.refresh()
            elif name == "READY_SUPPLEMENTAL":
                _scan_guilds(voice, data)
            elif name == "GUILD_CREATE":
                voice.scan_guild_payload(data)
            elif name == "VOICE_STATE_UPDATE":
                voice.on_voice_state_update(data)
            elif name == "VOICE_CHANNEL_STATUS_UPDATE":
                voice.on_channel_status_update(data)
            elif name in _STAGE_EVENTS:
                voice.on_stage_instance(name, data)
            elif name in _STRUCTURE_EVENTS:
                voice.on_structure_event(name, data)
            elif name == "MESSAGE_CREATE":
                commands.on_message(data)  # ignores everybody but the owner
                afk.on_message(data)  # ignores the owner

        gateway = GatewayClient(
            session=session,
            token=settings.token,
            url=identity.GATEWAY_URL,
            presence=presence.snapshot,
            dispatch=dispatch,
            accept=accept,
            tuning=settings.tuning,
            stats=self._stats,
        )
        presence.bind(gateway)

        def persist() -> None:
            store.save(
                PersistedState(
                    channel_id=voice.desired_channel_id,
                    self_mute=voice.muted,
                    self_deaf=voice.deafened,
                    rpc_enabled=presence.rpc_enabled,
                    auto_reply=afk.auto_reply,
                    afk=afk.afk,
                )
            )

        voice = VoiceKeeper(
            user_id=user_id,
            rest=rest,
            gateway=gateway,
            settings=settings.voice,
            tuning=settings.tuning,
            channel_id=channel_id,
            muted=muted,
            deafened=deafened,
            on_call_change=presence.set_call,
            on_state_change=persist,
            stats=self._stats,
        )

        afk = AfkManager(
            rest=rest,
            settings=settings.afk,
            user_id=user_id,
            auto_reply=auto_reply,
            afk=afk_note,
            on_state_change=persist,
            throttle=self._throttle,
        )

        started = time.monotonic()

        def describe() -> str:
            ping = f"{gateway.latency * 1000:.0f} ms" if gateway.latency is not None else "n/a"
            return (
                f"{voice.describe()}\n"
                f"rich presence: {'on' if presence.rpc_enabled else 'off'}\n"
                f"{afk.describe()}\n"
                f"since the program started: {self._stats.describe()}\n"
                f"gateway ping: {ping}, running for {format_duration(time.monotonic() - started)}"
            )

        commands = CommandRouter(
            settings=settings.commands,
            user_id=user_id,
            rest=rest,
            voice=voice,
            presence=presence,
            afk=afk,
            describe=describe,
            on_state_change=persist,
            on_stop=lambda: self.request_stop("the stop command"),
            on_restart=self.request_restart,
        )
        return _Runtime(gateway, voice, presence, afk, commands)

    def _summary(self, runtime: _Runtime) -> str:
        """The startup message: what is on right now. No secrets, no application ID, no links."""
        fixed = self._settings.describe()
        note = runtime.afk.afk
        lines = {
            "voice channel": runtime.voice.desired_channel_id or fixed["voice channel"],
            "self mute / deaf": f"{runtime.voice.muted} / {runtime.voice.deafened}",
            "rich presence": "on" if runtime.presence.rpc_enabled else "off",
            "afk": "off" if note is None else f"on: {note.message}" if note.message else "on",
            "afk auto-reply": "on" if runtime.afk.auto_reply else "off",
            "commands": fixed["commands"],
            "webhook logs": fixed["webhook logs"],
            "state file": fixed["state file"],
        }
        return "\n".join(f"{key}: {value}" for key, value in lines.items())

    async def _unless_stopped(self, work: Awaitable[_T]) -> _T | None:
        """Await *work*, giving up (``None``) as soon as a stop is requested."""
        task = asyncio.ensure_future(work)
        stopper = asyncio.ensure_future(self._stop.wait())
        try:
            await asyncio.wait({task, stopper}, return_when=asyncio.FIRST_COMPLETED)
            return task.result() if task.done() else None
        finally:
            for pending in (task, stopper):
                if not pending.done():
                    pending.cancel()
            await asyncio.gather(task, stopper, return_exceptions=True)

    async def _login(self, rest: DiscordREST) -> dict[str, Any] | None:
        """Fetch the account, retrying while Discord is unreachable. ``None`` means "stop"."""
        backoff = Backoff(2.0, 60.0)
        while not self._stop.is_set():
            try:
                return await self._unless_stopped(rest.get_current_user())
            except (Unauthorized, Forbidden) as exc:
                raise AuthenticationError(f"Discord refused the token ({exc.message})") from exc
            except REST_ERRORS as exc:
                delay = backoff.next()
                log.warning(
                    "Cannot reach Discord (%s); trying again in %.0fs", type(exc).__name__, delay
                )
                with contextlib.suppress(TimeoutError):
                    await asyncio.wait_for(self._stop.wait(), delay)
        return None

    def _exit_code(
        self,
        gateway_task: asyncio.Task[Any],
        voice_task: asyncio.Task[Any],
        mention: str | None = None,
    ) -> int:
        if self._stop.is_set():
            return EXIT_OK
        if gateway_task.done() and not gateway_task.cancelled():
            exc = gateway_task.exception()
            if isinstance(exc, AuthenticationError):
                return self._auth_failed(str(exc), mention)
            if exc is not None:
                log.critical(
                    "The gateway connection cannot be recovered: %s",
                    exc,
                    extra=event("\u274c Voicecord Max crashed", "error", mention=mention),
                )
                return EXIT_ERROR
        if voice_task.done() and not voice_task.cancelled():
            exc = voice_task.exception()
            if exc is not None:
                log.critical(
                    "The voice supervisor crashed",
                    exc_info=exc,
                    extra=event("\u274c Voicecord Max crashed", "error", mention=mention),
                )
                return EXIT_ERROR
        return EXIT_OK

    @staticmethod
    def _auth_failed(reason: str, mention: str | None = None) -> int:
        log.critical(
            "%s. Check DISCORD_TOKEN: the password may have changed or the token was reset.",
            reason,
            extra=event(f"{_ICON_LOCK} Token rejected", "error", mention=mention),
        )
        return EXIT_AUTH

    async def _shutdown(self, runtime: _Runtime, tasks: dict[str, asyncio.Task[Any]]) -> None:
        tasks["stop"].cancel()
        await runtime.commands.close()
        await runtime.afk.close()
        tasks["voice"].cancel()
        await asyncio.gather(tasks["voice"], return_exceptions=True)
        await runtime.voice.stop()
        await runtime.presence.stop()
        await runtime.gateway.close()  # ends the session, which also removes us from voice
        try:
            async with asyncio.timeout(_GATEWAY_STOP_TIMEOUT):
                await asyncio.gather(tasks["gateway"], return_exceptions=True)
        except TimeoutError:  # e.g. asleep in the reconnect back-off
            tasks["gateway"].cancel()
            await asyncio.gather(tasks["gateway"], return_exceptions=True)

    # -- configuration check ---------------------------------------------------------------------

    async def check(self) -> int:
        """Verify the token, channel, webhook and server icon. Changes nothing."""
        settings = self._settings
        timeout = aiohttp.ClientTimeout(total=None, sock_connect=15)
        failures = 0
        async with aiohttp.ClientSession(timeout=timeout) as session:
            rest = DiscordREST(session, settings.token, retries=1)
            try:
                user = await rest.get_current_user()
            except (Unauthorized, Forbidden) as exc:
                self._say("FAIL", "token", f"Discord refused it ({exc.message})")
                return EXIT_AUTH
            except REST_ERRORS as exc:
                self._say("FAIL", "token", f"could not reach Discord ({type(exc).__name__})")
                return EXIT_ERROR
            name = user.get("global_name") or user.get("username") or "?"
            self._say("OK", "token", f"signed in as {name}")

            icon_url: str | None = None
            if settings.voice.channel_id is None:
                self._say("SKIP", "voice channel", "VOICE_CHANNEL_ID is not set")
            else:
                try:
                    found = await lookup_channel(rest, settings.voice.channel_id)
                except VoiceError as exc:
                    failures += 1
                    self._say("FAIL", "voice channel", str(exc))
                else:
                    icon_url = found.guild.icon_url
                    self._say(
                        "OK",
                        "voice channel",
                        f"{found.channel.kind} '{found.channel.name}' in '{found.guild.name}'",
                    )

            if settings.webhook.url is None:
                self._say("SKIP", "webhook", "WEBHOOK_URL is not set")
            elif not await self._check_webhook(session):
                failures += 1

            if icon_url is None:
                self._say("SKIP", "server icon", "no channel to take the server icon from")
            else:
                try:
                    asset = await rest.create_external_asset(settings.rpc.application_id, icon_url)
                except REST_ERRORS as exc:
                    asset = None
                    detail = str(exc)
                else:
                    detail = "Discord returned no image"
                if asset is None:
                    failures += 1
                    self._say("FAIL", "server icon", f"the application cannot use it: {detail}")
                else:
                    self._say("OK", "server icon", "usable in the rich presence")
        print("All checks passed." if failures == 0 else f"{failures} check(s) failed.")
        return EXIT_OK if failures == 0 else EXIT_ERROR

    async def _check_webhook(self, session: aiohttp.ClientSession) -> bool:
        url = self._settings.webhook.url
        if url is None:
            return True
        try:
            async with session.get(
                url.reveal(), timeout=aiohttp.ClientTimeout(total=15)
            ) as response:
                if response.status == 200:
                    body = await response.json(content_type=None)
                    label = body.get("name") if isinstance(body, dict) else None
                    self._say("OK", "webhook", f"'{label or 'unnamed'}' accepts messages")
                    return True
                self._say("FAIL", "webhook", f"Discord answered HTTP {response.status}")
        except (aiohttp.ClientError, TimeoutError) as exc:
            self._say("FAIL", "webhook", f"could not reach Discord ({type(exc).__name__})")
        return False

    def _say(self, verdict: str, what: str, detail: str) -> None:
        print(self._redactor(f"[{verdict:^4}] {what}: {detail}"))


def _has_own_voice_state(guild: dict[str, Any], user_id: str) -> bool:
    return any(
        isinstance(state, dict) and str(state.get("user_id")) == user_id
        for state in guild.get("voice_states") or ()
    )


def _scan_guilds(voice: VoiceKeeper, payload: Any) -> None:
    guilds = payload.get("guilds") if isinstance(payload, dict) else None
    for guild in guilds if isinstance(guilds, list) else ():
        if isinstance(guild, dict):
            voice.scan_guild_payload(guild)
