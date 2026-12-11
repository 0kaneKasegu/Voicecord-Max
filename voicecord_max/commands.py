"""Owner-only chat commands: type ``vc!help`` in any chat of your own account.

Only messages written by this very account are ever considered, so nobody else can steer it,
however the prefix is guessed. The command message is edited into its answer and deleted a few
seconds later; the result is also written to the log (and so to the webhook).
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import re
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass
from typing import Any

from .afk import AfkManager
from .config import CommandSettings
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
_SWITCH_WORDS = (_ON | _OFF | {"toggle"}) - {""}
_STATUS_PREFIX = re.compile(r"^status\s*:\s*", re.IGNORECASE)  # only at the very start
_RPC_NAMES = frozenset({"rpc", "richpresence", "presence"})
_AUTOREPLY_NAMES = frozenset({"autoreply", "afkreply", "afkautoreply", "autoresponder"})


@dataclass(frozen=True, slots=True)
class CommandResult:
    ok: bool
    message: str
    #: Runs once the answer is written, for a command that ends the program or restarts it.
    after: Callable[[], None] | None = None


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
        afk: AfkManager,
        describe: Callable[[], str],
        on_state_change: Callable[[], None],
        on_stop: Callable[[], None],
        on_restart: Callable[[], None],
    ) -> None:
        self._settings = settings
        self._user_id = user_id
        self._rest = rest
        self._voice = voice
        self._presence = presence
        self._afk = afk
        self._describe = describe
        self._on_state_change = on_state_change
        self._on_stop = on_stop
        self._on_restart = on_restart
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
            "afk": self._afk_command,
            "toggle": self._toggle,
            "rpc": self._rpc,
            "autoreply": self._autoreply,
            "refresh": self._refresh,
            "stop": self._shut_down,
            "shutdown": self._shut_down,
            "restart": self._restart,
            "reboot": self._restart,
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
        mark = _OK_MARK if result.ok else _FAIL_MARK
        if result.ok and name == "help":
            # The webhook gets the list laid out in blocks, one under the other.
            log.info(
                "Command list sent. Only you can use these commands, in any chat of your "
                "account (<required>, [optional]).",
                extra=event(
                    "\U0001f4d6 Voicecord Max commands",
                    "info",
                    fields=[(title, "\n".join(lines)) for title, lines in self._help_sections()],
                    inline=False,
                ),
            )
        else:
            log.log(
                logging.INFO if result.ok else logging.WARNING,
                "Command %s: %s",
                name,
                result.message,
                extra=event(f"{mark} Command: {name}", "success" if result.ok else "warn"),
            )
        await self._reply(channel_id, message_id, result)
        if result.after is not None:
            result.after()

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

    def _help_sections(self) -> list[tuple[str, list[str]]]:
        """The commands in groups, ``(heading, lines)``; the chat and the webhook both show them."""
        p = self._settings.prefix
        return [
            (
                "\U0001f50a Voice",
                [
                    f"`{p}join <channel id | #mention | link | name>` move to a voice or stage "
                    "channel; without an argument, rejoin the current one",
                    f"`{p}leave` leave voice but stay online",
                    f"`{p}mute [on|off|toggle]` \u00b7 `{p}unmute`",
                    f"`{p}deaf [on|off|toggle]` \u00b7 `{p}undeaf` (deafening also mutes)",
                ],
            ),
            (
                "\U0001f4a4 AFK",
                [
                    f"`{p}afk set status: <text>` go AFK: DMs and mentions get an automatic reply",
                    f"`{p}afk clear` end AFK (only {self._afk_grace()} s after it was set)",
                    f"`{p}afk` show the AFK state",
                ],
            ),
            (
                "\U0001f39b\ufe0f Switches",
                [
                    f"`{p}toggle rpc [on|off]` rich presence (also `{p}rpc`)",
                    f"`{p}toggle autoreply [on|off]` AFK auto-reply (also `{p}autoreply`)",
                ],
            ),
            (
                "\u2139\ufe0f Status",
                [
                    f"`{p}info` what the account is doing right now",
                    f"`{p}refresh` reload the channel and server details now "
                    "(they also reload by themselves)",
                ],
            ),
            (
                "\u2699\ufe0f Control",
                [
                    f"`{p}restart` start again with a fresh connection to Discord",
                    f"`{p}stop` shut Voicecord Max down; the account goes offline",
                ],
            ),
        ]

    async def _help(self, call: _Call) -> CommandResult:
        blocks = ["**Voicecord Max commands** (only you can use them)"]
        for title, lines in self._help_sections():
            blocks.append("\n".join([f"**{title}**", *lines]))
        return CommandResult(True, "\n\n".join(blocks))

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

    async def _afk_command(self, call: _Call) -> CommandResult:
        p = self._settings.prefix
        words = call.args.split(None, 1)
        action = words[0].lower() if words else ""
        rest = words[1] if len(words) > 1 else ""
        if action == "set":
            record = self._afk.set(_STATUS_PREFIX.sub("", rest, count=1))
            note = f": {record.message}" if record.message else ""
            replies = (
                "Anyone who messages or mentions you gets an automatic reply."
                if self._afk.auto_reply
                else f"Auto-reply is off, so nobody is answered (`{p}toggle autoreply on`)."
            )
            return CommandResult(
                True,
                f"You are AFK{note}. {replies} `{p}afk clear` works in {self._afk_grace()} s.",
            )
        if action == "clear":
            if not self._afk.clear():
                return CommandResult(True, "You are not AFK.")
            return CommandResult(True, "AFK is off.")
        if action:
            raise ValueError(f"Use `{p}afk set status: <text>` or `{p}afk clear`.")
        if self._afk.afk is None:
            return CommandResult(True, f"You are not AFK. `{p}afk set status: <text>` turns it on.")
        return CommandResult(True, self._afk.describe().replace("afk: on", "AFK is on", 1))

    async def _toggle(self, call: _Call) -> CommandResult:
        p = self._settings.prefix
        words = call.args.lower().split()
        switch = words.pop() if words and words[-1] in _SWITCH_WORDS else ""
        target = re.sub(r"[\s_-]+", "", "".join(words))
        if target in _RPC_NAMES:
            return await self._set_rpc(switch)
        if target in _AUTOREPLY_NAMES:
            return await self._set_autoreply(switch)
        what = f"`{p}toggle rpc [on|off]` or `{p}toggle autoreply [on|off]`"
        if target:
            raise ValueError(f"Cannot toggle {call.args!r}. Use {what}.")
        raise ValueError(f"Toggle what? {what}.")

    async def _rpc(self, call: _Call) -> CommandResult:
        return await self._set_rpc(call.args.strip().lower())

    async def _autoreply(self, call: _Call) -> CommandResult:
        return await self._set_autoreply(call.args.strip().lower())

    async def _set_rpc(self, switch: str) -> CommandResult:
        current = self._presence.rpc_enabled
        wanted = not current if not switch else parse_switch(switch, current)
        self._presence.set_rpc_enabled(wanted)
        self._on_state_change()
        if not wanted:
            return CommandResult(True, "Rich presence is off.")
        if self._voice.current_call() is None:
            return CommandResult(
                True, "Rich presence is on. It shows once you are in a voice channel."
            )
        return CommandResult(True, "Rich presence is on.")

    async def _set_autoreply(self, switch: str) -> CommandResult:
        current = self._afk.auto_reply
        wanted = not current if not switch else parse_switch(switch, current)
        self._afk.set_auto_reply(wanted)
        if wanted:
            return CommandResult(True, "AFK auto-reply is on.")
        return CommandResult(True, "AFK auto-reply is off. Nobody gets an answer while it is off.")

    def _afk_grace(self) -> str:
        return f"{self._afk.clear_grace:g}"

    async def _shut_down(self, call: _Call) -> CommandResult:
        return CommandResult(
            True,
            "Shutting down. The account goes offline and leaves voice until the program is "
            "started again.",
            after=self._on_stop,
        )

    async def _restart(self, call: _Call) -> CommandResult:
        return CommandResult(
            True,
            "Restarting with a fresh connection to Discord; back in a few seconds. "
            "The voice channel, mute, AFK and switches are kept.",
            after=self._on_restart,
        )

    async def _refresh(self, call: _Call) -> CommandResult:
        if not await self._voice.refresh_metadata():
            return CommandResult(
                False, "Nothing to refresh: no voice channel, or Discord is unreachable."
            )
        self._presence.refresh()
        return CommandResult(True, "Reloaded the channel and server details.")
