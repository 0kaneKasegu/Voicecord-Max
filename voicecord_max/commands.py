"""Owner-only chat commands: type ``vc!help`` in any chat of your own account.

Only messages written by this very account are ever considered, so nobody else can steer it,
however the prefix is guessed. The command message is edited into its answer and deleted a few
seconds later; the result is also written to the log (and so to the webhook).
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass
from typing import Any

from .config import CommandSettings, parse_status
from .logging_setup import event
from .presence import PresenceManager
from .rest import REST_ERRORS, DiscordREST
from .utils import truncate
from .voice import VoiceError, VoiceKeeper

log = logging.getLogger(__name__)

_MAX_QUEUED = 10  # commands waiting for their turn; more than that is a runaway script
_MAX_MESSAGE = 2000  # Discord's limit for a message
_DELETE_TIMEOUT = 3.0
_OK_MARK = "\u2705"
_FAIL_MARK = "\u274c"
_ON = frozenset({"", "on", "true", "yes", "y", "1"})
_OFF = frozenset({"off", "false", "no", "n", "0"})


@dataclass(frozen=True, slots=True)
class CommandResult:
    ok: bool
    message: str


@dataclass(frozen=True, slots=True)
class _Call:
    name: str
    args: str
    guild_id: str | None  # the server the command was typed in, if any


_Handler = Callable[[_Call], Awaitable[CommandResult]]


def parse_switch(args: str, current: bool) -> bool:
    """``on`` / ``off`` / ``toggle`` (no argument means on) -> the wanted state."""
    word = args.strip().lower()
    if word in _ON:
        return True
    if word in _OFF:
        return False
    if word == "toggle":
        return not current
    raise ValueError("Use on, off or toggle.")


class CommandRouter:
    def __init__(
        self,
        *,
        settings: CommandSettings,
        user_id: str,
        rest: DiscordREST,
        voice: VoiceKeeper,
        presence: PresenceManager,
        describe: Callable[[], str],
        on_state_change: Callable[[], None],
    ) -> None:
        self._settings = settings
        self._user_id = user_id
        self._rest = rest
        self._voice = voice
        self._presence = presence
        self._describe = describe
        self._on_state_change = on_state_change
        self._lock = asyncio.Lock()  # commands run one at a time, in the order they were typed
        self._commands: set[asyncio.Task[None]] = set()
        self._deletions: set[asyncio.Task[None]] = set()
        self._handlers: dict[str, _Handler] = {
            "help": self._help,
            "info": self._info,
            "mute": self._mute,
            "unmute": self._unmute,
            "deaf": self._deaf,
            "deafen": self._deaf,
            "undeaf": self._undeaf,
            "undeafen": self._undeaf,
            "join": self._join,
            "move": self._join,
            "switch": self._join,
            "leave": self._leave,
            "disconnect": self._leave,
            "status": self._status,
            "refresh": self._refresh,
        }

    # -- entry points --------------------------------------------------------------------------

    def on_message(self, message: Mapping[str, Any]) -> None:
        """Handle a ``MESSAGE_CREATE`` payload. Returns at once; the work runs in a task.

        It must not run inline in the gateway's event loop: a ``join`` waits for Discord's
        confirmation, which arrives through that very loop.
        """
        if not self._settings.enabled:
            return
        author = message.get("author")
        if not isinstance(author, dict) or str(author.get("id")) != self._user_id:
            return
        content = message.get("content")
        prefix = self._settings.prefix
        if not isinstance(content, str) or not content.startswith(prefix):
            return
        channel_id = str(message.get("channel_id") or "")
        message_id = str(message.get("id") or "")
        if not channel_id or not message_id:
            return
        if self._settings.channel_ids and channel_id not in self._settings.channel_ids:
            return
        if len(self._commands) >= _MAX_QUEUED:
            log.warning("Too many commands are waiting; ignoring this one")
            return
        guild_id = str(message["guild_id"]) if message.get("guild_id") else None
        task = asyncio.get_running_loop().create_task(
            self._handle(channel_id, message_id, guild_id, content[len(prefix) :])
        )
        self._commands.add(task)
        task.add_done_callback(self._commands.discard)

    async def close(self) -> None:
        for task in list(self._commands):
            task.cancel()
        await asyncio.gather(*self._commands, return_exceptions=True)
        # Each pending deletion removes its message right away instead of leaving it behind.
        for task in list(self._deletions):
            task.cancel()
        await asyncio.gather(*self._deletions, return_exceptions=True)

    # -- running a command ---------------------------------------------------------------------

    async def _handle(
        self, channel_id: str, message_id: str, guild_id: str | None, body: str
    ) -> None:
        parts = body.split(None, 1)
        name = truncate(parts[0].lower(), 32) if parts else "help"
        call = _Call(name, parts[1].strip() if len(parts) > 1 else "", guild_id)
        handler = self._handlers.get(name)
        async with self._lock:
            if handler is None:
                result = CommandResult(
                    False, f"Unknown command `{name}`. Try `{self._settings.prefix}help`."
                )
            else:
                result = await self._execute(handler, call)
        if not result.ok:
            level = logging.WARNING
        else:
            level = logging.DEBUG if name == "help" else logging.INFO
        mark = _OK_MARK if result.ok else _FAIL_MARK
        log.log(
            level,
            "Command %s: %s",
            name,
            result.message,
            extra=event(f"{mark} Command: {name}", "success" if result.ok else "warn"),
        )
        await self._reply(channel_id, message_id, result)

    async def _execute(self, handler: _Handler, call: _Call) -> CommandResult:
        try:
            return await handler(call)
        except (VoiceError, ValueError) as exc:
            return CommandResult(False, str(exc))
        except Exception:
            log.exception("The %s command failed", call.name)
            return CommandResult(False, "Something went wrong; check the logs.")

    async def _reply(self, channel_id: str, message_id: str, result: CommandResult) -> None:
        mark = _OK_MARK if result.ok else _FAIL_MARK
        try:
            await self._rest.edit_message(
                channel_id, message_id, truncate(f"{mark} {result.message}", _MAX_MESSAGE)
            )
        except REST_ERRORS as exc:
            log.debug("Could not edit the command message: %s", exc)
        if self._settings.delete_after > 0:
            task = asyncio.get_running_loop().create_task(
                self._delete_later(channel_id, message_id)
            )
            self._deletions.add(task)
            task.add_done_callback(self._deletions.discard)

    async def _delete_later(self, channel_id: str, message_id: str) -> None:
        try:
            await asyncio.sleep(self._settings.delete_after)
        except asyncio.CancelledError:
            await self._delete(channel_id, message_id)
            raise
        await self._delete(channel_id, message_id)

    async def _delete(self, channel_id: str, message_id: str) -> None:
        with contextlib.suppress(*REST_ERRORS):
            async with asyncio.timeout(_DELETE_TIMEOUT):
                await self._rest.delete_message(channel_id, message_id)

    # -- the commands --------------------------------------------------------------------------

    async def _help(self, call: _Call) -> CommandResult:
        p = self._settings.prefix
        return CommandResult(
            True,
            "\n".join(
                [
                    "**Voicecord Max commands**",
                    f"`{p}mute [on|off|toggle]`, `{p}unmute`",
                    f"`{p}deaf [on|off|toggle]`, `{p}undeaf` (deafening also mutes)",
                    f"`{p}join <channel id | #mention | link | name>` move to another voice or "
                    "stage channel; without an argument, rejoin the current one",
                    f"`{p}leave` leave voice but stay online",
                    f"`{p}status [online|idle|dnd]` show or change the status",
                    f"`{p}info` what the account is doing right now",
                    f"`{p}refresh` reload channel and server details for the presence",
                ]
            ),
        )

    async def _info(self, call: _Call) -> CommandResult:
        return CommandResult(True, self._describe())

    async def _mute(self, call: _Call) -> CommandResult:
        current = self._voice.muted or self._voice.deafened
        wanted = parse_switch(call.args, current)
        return await self._set_mute(wanted)

    async def _unmute(self, call: _Call) -> CommandResult:
        return await self._set_mute(False)

    async def _set_mute(self, wanted: bool) -> CommandResult:
        if wanted:
            await self._voice.set_flags(muted=True)
            text = "Muted."
        elif self._voice.deafened:
            # Like the Discord client: you cannot be unmuted while deafened.
            await self._voice.set_flags(muted=False, deafened=False)
            text = "Unmuted and undeafened."
        else:
            await self._voice.set_flags(muted=False)
            text = "Unmuted."
        return CommandResult(True, text + self._offline_note())

    async def _deaf(self, call: _Call) -> CommandResult:
        wanted = parse_switch(call.args, self._voice.deafened)
        return await self._set_deaf(wanted)

    async def _undeaf(self, call: _Call) -> CommandResult:
        return await self._set_deaf(False)

    async def _set_deaf(self, wanted: bool) -> CommandResult:
        await self._voice.set_flags(deafened=wanted)
        if wanted:
            text = "Deafened (this also mutes)."
        else:
            text = "Undeafened, still muted." if self._voice.muted else "Undeafened."
        return CommandResult(True, text + self._offline_note())

    def _offline_note(self) -> str:
        if self._voice.current_call() is None:
            return " It applies as soon as the account is in a voice channel."
        return ""

    async def _join(self, call: _Call) -> CommandResult:
        if not call.args:
            outcome = await self._voice.rejoin()
        else:
            outcome = await self._voice.join(call.args, guild_hint=call.guild_id)
        where = f"{outcome.channel.kind} **{outcome.channel.name}** in **{outcome.guild.name}**"
        if outcome.connected:
            return CommandResult(True, f"In the {where}.")
        return CommandResult(
            False,
            f"Asked Discord to join the {where} but it has not confirmed yet. "
            "I keep trying; the log says why if it fails (permissions, a full channel).",
        )

    async def _leave(self, call: _Call) -> CommandResult:
        if await self._voice.leave():
            return CommandResult(
                True,
                f"Left voice; still online. `{self._settings.prefix}join <channel>` to come back.",
            )
        return CommandResult(True, "Not in a voice channel.")

    async def _status(self, call: _Call) -> CommandResult:
        if not call.args:
            return CommandResult(True, f"Status is {self._presence.status.value}.")
        status = parse_status(call.args)
        self._presence.set_status(status)
        self._on_state_change()
        return CommandResult(True, f"Status is now {status.value}.")

    async def _refresh(self, call: _Call) -> CommandResult:
        if not await self._voice.refresh_metadata():
            return CommandResult(
                False, "Nothing to refresh: no voice channel, or Discord is unreachable."
            )
        self._presence.refresh()
        return CommandResult(True, "Reloaded the channel and server details.")
