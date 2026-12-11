"""Keeps the account parked in a voice or stage channel, whatever Discord does to the session.

How it works
------------
Discord shows a user as "in" a voice channel as soon as the gateway session reports it with a
*voice state update* (opcode 4), and keeps showing it for as long as that session lives. No audio
connection is needed, so there is no UDP socket, no encryption handshake and no CPU cost.

``VoiceKeeper`` therefore only has to make sure that (a) the desired voice state is re-sent whenever
a new gateway session starts and (b) the account is put back if Discord removes or moves it.
"""

from __future__ import annotations

import asyncio
import contextlib
import dataclasses
import logging
import time
from collections import deque
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Any

from .config import Tuning, VoiceSettings
from .gateway import OP_VOICE_STATE_UPDATE, GatewayClient
from .logging_setup import event
from .models import VOICE_CHANNEL_TYPES, CallInfo, ChannelInfo, ConnectionStats, GuildInfo
from .rest import REST_ERRORS, DiscordREST, Forbidden, NotFound
from .utils import parse_channel_ref

log = logging.getLogger(__name__)

#: The reason recorded when Discord removes the account from voice altogether.
_DISCONNECTED = "disconnected from voice"


class VoiceError(Exception):
    """A problem with a voice request that is safe to show to the user."""


@dataclass(frozen=True, slots=True)
class ChannelLookup:
    channel: ChannelInfo
    guild: GuildInfo
    status: str | None
    #: ``False`` when Discord's answer carried no status information at all.
    status_known: bool


@dataclass(frozen=True, slots=True)
class JoinOutcome:
    channel: ChannelInfo
    guild: GuildInfo
    connected: bool


def _text(value: Any) -> str | None:
    if value is None:
        return None
    return str(value).strip() or None


def _opt_id(value: Any) -> str | None:
    return str(value) if value else None


async def lookup_channel(rest: DiscordREST, channel_id: str) -> ChannelLookup:
    """Fetch a voice/stage channel with its server and status; raises ``VoiceError``."""
    try:
        data = await rest.get_channel(channel_id)
        channel = ChannelInfo.from_api(data)
        if channel.type not in VOICE_CHANNEL_TYPES or not channel.guild_id:
            raise VoiceError("That is not a voice or stage channel in a server.")
        guild = GuildInfo.from_api(await rest.get_guild(channel.guild_id))
        status: str | None = None
        known = False
        if channel.is_stage:
            stage = await rest.get_stage_instance(channel.id)
            status = _text(stage.get("topic")) if stage else None
            known = True
        elif "status" in data:
            status = _text(data["status"])
            known = True
    except NotFound:
        raise VoiceError("Channel not found, or this account cannot see it.") from None
    except Forbidden:
        raise VoiceError("This account is not allowed to view that channel.") from None
    except REST_ERRORS as exc:
        raise VoiceError(f"Could not reach Discord ({type(exc).__name__}).") from exc
    return ChannelLookup(channel, guild, status, known)


class VoiceKeeper:
    def __init__(
        self,
        *,
        user_id: str,
        rest: DiscordREST,
        gateway: GatewayClient,
        settings: VoiceSettings,
        tuning: Tuning,
        channel_id: str | None,
        muted: bool,
        deafened: bool,
        on_call_change: Callable[[CallInfo | None], None],
        on_state_change: Callable[[], None],
        stats: ConnectionStats | None = None,
        clock: Callable[[], float] = time.time,
    ) -> None:
        self._user_id = user_id
        self._rest = rest
        self._gateway = gateway
        self._settings = settings
        self._tuning = tuning
        self._on_call_change = on_call_change
        self._on_state_change = on_state_change
        self._clock = clock

        self.muted = muted
        self.deafened = deafened
        #: Drops and rejoin attempts since the program started (shown in the webhook messages).
        self.stats = stats if stats is not None else ConnectionStats()
        self._recovering = False  # dropped out of the call and not back in it yet

        self._desired_id = channel_id  # where we want to be
        self._desired: ChannelInfo | None = None  # ... resolved (name, server, type)
        self._guild: GuildInfo | None = None
        self._status: str | None = None  # voice channel status / stage topic

        self._actual_id: str | None = None  # where Discord says this session is
        self._actual_guild_id: str | None = None
        self._other_session_channel: str | None = None
        self._attempted_in_session = False
        self._handled_session_id: str | None = None  # session whose READY we have processed

        self._call_channel: str | None = None
        self._started_at: float | None = None
        self._left_at: float | None = None
        self._last_emitted: CallInfo | None = None

        self._lock = asyncio.Lock()
        self._changed = asyncio.Event()
        self._wake = asyncio.Event()
        self._settle = False
        self._pending_disruption: str | None = None
        self._disruptions: deque[float] = deque()
        self._cooldown_until = 0.0
        self._next_attempt_at = 0.0
        self._failures = 0
        self._announced_yield = False
        self._last_refresh = 0.0
        self._tasks: set[asyncio.Task[None]] = set()

    # -- state ---------------------------------------------------------------------------------

    @property
    def desired_channel_id(self) -> str | None:
        return self._desired_id

    @property
    def yielding(self) -> bool:
        """``True`` while another session of the account is in voice and we keep out of its way."""
        return self._settings.yield_to_other_sessions and self._other_session_channel is not None

    def current_call(self) -> CallInfo | None:
        desired = self._desired
        if (
            desired is None
            or self._guild is None
            or self._started_at is None
            or self._actual_id != desired.id
        ):
            return None
        return CallInfo(self._guild, desired, self._status, self._started_at)

    def describe(self) -> str:
        call = self.current_call()
        if call is not None:
            where = (
                f"In **{call.channel.name}** ({call.guild.name}) since <t:{int(call.started_at)}:R>"
            )
        elif self._desired is not None:
            where = f"Target **{self._desired.name}**, not connected"
            if self.yielding:
                where += " (another session of this account is in voice)"
        elif self._desired_id is not None:
            where = f"Target channel {self._desired_id}, not resolved yet"
        else:
            where = "Not in a voice channel"
        flags = (
            f"muted: {'yes' if self.muted or self.deafened else 'no'}, "
            f"deafened: {'yes' if self.deafened else 'no'}"
        )
        return f"{where}\n{flags}"

    # -- lifecycle -----------------------------------------------------------------------------

    def start(self) -> None:
        """Note the starting point; the supervisor resolves the channel once connected."""
        if self._desired_id is None:
            log.warning("No voice channel is set; use the join command to pick one")

    async def run(self) -> None:
        """Supervisor loop: wakes on events and on a timer, and repairs the voice state."""
        while True:
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(self._wake.wait(), self._tuning.watchdog_interval)
            self._wake.clear()
            try:
                await self._reconcile()
                await self._maybe_refresh()
            except Exception:
                log.exception("Voice supervisor error")

    async def stop(self) -> None:
        for task in list(self._tasks):
            task.cancel()
        await asyncio.gather(*self._tasks, return_exceptions=True)

    # -- commands ------------------------------------------------------------------------------

    async def resolve_ref(self, ref: str, guild_hint: str | None = None) -> str:
        """Turn an ID, mention, link or (in a server) a channel name into a channel ID."""
        channel_id = parse_channel_ref(ref)
        if channel_id is not None:
            return channel_id
        guild_id = guild_hint or (self._desired.guild_id if self._desired else None)
        if guild_id is None:
            raise VoiceError("Give a channel ID, a #mention or a channel link.")
        try:
            channels = await self._rest.get_guild_channels(guild_id)
        except REST_ERRORS:
            raise VoiceError("Could not list the channels of this server.") from None
        wanted = ref.strip().lstrip("#").casefold()
        voice = [c for c in channels if c.get("type") in VOICE_CHANNEL_TYPES]
        matches = [c for c in voice if str(c.get("name", "")).casefold() == wanted] or [
            c for c in voice if wanted in str(c.get("name", "")).casefold()
        ]
        if len(matches) == 1:
            return str(matches[0]["id"])
        if not matches:
            raise VoiceError(f"No voice or stage channel matches {ref!r}.")
        names = ", ".join(str(c.get("name")) for c in matches[:5])
        raise VoiceError(f"Several channels match ({names}); use the ID instead.")

    async def join(self, ref: str, *, guild_hint: str | None = None) -> JoinOutcome:
        """Move to (or stay in) a channel and wait for Discord to confirm."""
        channel_id = await self.resolve_ref(ref, guild_hint)
        lookup = await lookup_channel(self._rest, channel_id)
        async with self._lock:
            self._desired_id = lookup.channel.id
            self._status = None
            self._apply_lookup(lookup)
            # An explicit request overrides yielding, cool-downs and back-off.
            self._other_session_channel = None
            self._cooldown_until = 0.0
            self._next_attempt_at = 0.0
            self._failures = 0
            self._pending_disruption = None
            self._disruptions.clear()
            self._changed.set()
            sent = await self._send_state()
        self._on_state_change()
        connected = sent and await self._wait_connected(self._tuning.confirm_timeout)
        self._wake.set()  # if it did not confirm, the supervisor keeps trying
        return JoinOutcome(lookup.channel, lookup.guild, connected)

    async def rejoin(self) -> JoinOutcome:
        if self._desired_id is None:
            raise VoiceError("There is no channel to rejoin; give one: join <channel>.")
        return await self.join(self._desired_id)

    async def leave(self) -> bool:
        """Leave voice and stay out until the next join. Returns whether we had a target."""
        async with self._lock:
            had_target = self._desired_id is not None
            guild_id = self._actual_guild_id or (self._desired.guild_id if self._desired else None)
            in_voice = self._actual_id is not None
            self._desired_id = None
            self._desired = None
            self._status = None
            self._pending_disruption = None
            self._changed.set()
            if guild_id and in_voice:
                await self._gateway.send(
                    OP_VOICE_STATE_UPDATE,
                    {
                        "guild_id": guild_id,
                        "channel_id": None,
                        "self_mute": False,
                        "self_deaf": False,
                    },
                )
        self._on_state_change()
        self._emit()
        return had_target

    async def set_flags(self, *, muted: bool | None = None, deafened: bool | None = None) -> None:
        """Change self-mute and / or self-deafen at once (``None`` keeps a flag as it is).

        Like the Discord client, deafening also mutes; undeafening goes back to whatever the
        explicit mute flag says.
        """
        if muted is not None:
            self.muted = muted
        if deafened is not None:
            self.deafened = deafened
        await self._push_flags()

    async def refresh_metadata(self, *, force: bool = False) -> bool:
        """Re-read channel name, server name/icon and status from Discord.

        The presence is pushed again only if something changed, unless *force* is set.
        """
        desired = self._desired
        if desired is None:
            return False
        try:
            lookup = await lookup_channel(self._rest, desired.id)
        except VoiceError as exc:
            log.debug("Metadata refresh failed: %s", exc)
            return False
        if self._desired is None or self._desired.id != lookup.channel.id:
            return False  # the target changed while we were asking
        self._desired = lookup.channel
        self._guild = lookup.guild
        if lookup.status_known:
            self._status = lookup.status
        self._emit(force=force)
        return True

    # -- gateway events ------------------------------------------------------------------------

    def on_new_session(self) -> None:
        """A brand-new gateway session started (READY): any earlier voice state is gone."""
        if self._desired is not None and self._actual_id == self._desired.id:
            self._note_left()
            self._count_disconnect()
            log.warning(
                "The connection to Discord was replaced, so the account left **%s**; rejoining.",
                self._desired.name,
                extra=self._drop_event("\U0001f50c Voice disconnected", "warn", mention=True),
            )
        self._actual_id = None
        self._actual_guild_id = None
        self._attempted_in_session = False
        self._handled_session_id = self._gateway.session_id
        self._other_session_channel = None
        self._announced_yield = False
        self._changed.set()
        self._wake.set()
        self._emit()

    def on_resumed(self) -> None:
        self._wake.set()

    def scan_guild_payload(self, guild: Mapping[str, Any]) -> None:
        """Look for our own voice state in a server payload (READY / GUILD_CREATE)."""
        for state in guild.get("voice_states") or ():
            if (
                isinstance(state, dict)
                and str(state.get("user_id")) == self._user_id
                and state.get("session_id")  # without a session we cannot tell whose it is
            ):
                self.on_voice_state_update({**state, "guild_id": guild.get("id")})

    def on_voice_state_update(self, data: Mapping[str, Any]) -> None:
        if str(data.get("user_id")) != self._user_id:
            return
        channel_id = _opt_id(data.get("channel_id"))
        session_id = data.get("session_id")
        if session_id is not None and session_id != self._gateway.session_id:
            self._on_other_session(channel_id)
        else:
            self._on_own_state(channel_id, _opt_id(data.get("guild_id")))

    def on_channel_status_update(self, data: Mapping[str, Any]) -> None:
        desired = self._desired
        if desired is None or str(data.get("id")) != desired.id:
            return
        self._status = _text(data.get("status"))
        self._emit()

    def on_stage_instance(self, name: str, data: Mapping[str, Any]) -> None:
        desired = self._desired
        if desired is None or str(data.get("channel_id")) != desired.id:
            return
        self._status = None if name.endswith("DELETE") else _text(data.get("topic"))
        self._emit()

    def on_structure_event(self, name: str, data: Mapping[str, Any]) -> None:
        """Channel or server renamed / deleted: keep the presence (and the target) accurate."""
        desired = self._desired
        if desired is None:
            return
        target = str(data.get("id"))
        if name == "CHANNEL_UPDATE" and target == desired.id:
            if data.get("name"):
                self._desired = dataclasses.replace(desired, name=str(data["name"]))
            if "status" in data and not desired.is_stage:
                self._status = _text(data["status"])
        elif name == "GUILD_UPDATE" and target == desired.guild_id and self._guild is not None:
            self._guild = dataclasses.replace(
                self._guild,
                name=str(data.get("name") or self._guild.name),
                icon=(data.get("icon") or None) if "icon" in data else self._guild.icon,
            )
        elif name == "CHANNEL_DELETE" and target == desired.id:
            self._park("The voice channel was deleted.")
        elif name == "GUILD_DELETE" and target == desired.guild_id and not data.get("unavailable"):
            self._park("This account is no longer in that server.")
        else:
            return
        self._emit()

    # -- internals: reacting to what Discord tells us -------------------------------------------

    def _on_other_session(self, channel_id: str | None) -> None:
        previous = self._other_session_channel
        if (
            channel_id is not None
            and not self._attempted_in_session
            and channel_id == self._desired_id
        ):
            # Most likely what is left of our own previous run (a crash does not clear voice
            # state at once). We are about to take that place over, so do not step aside.
            log.debug("Ignoring a leftover voice state of an older session")
            return
        self._other_session_channel = channel_id
        if channel_id is not None:
            self._pending_disruption = None  # not a fault: the user is using voice elsewhere
            if previous != channel_id and self._settings.yield_to_other_sessions:
                log.info(
                    "Another session of this account is in a voice channel; staying out of the way",
                    extra=event("\u23f8\ufe0f Yielding to your other session", "info"),
                )
        elif previous is not None:
            log.info(
                "The other session left voice; rejoining soon",
                extra=event("\u25b6\ufe0f Other session left voice", "info"),
            )
            self._settle = True
            self._wake.set()
        self._changed.set()

    def _on_own_state(self, channel_id: str | None, guild_id: str | None) -> None:
        previous = self._actual_id
        desired = self._desired
        self._actual_id = channel_id
        self._actual_guild_id = guild_id if channel_id else None
        if channel_id == previous:  # only the mute / deaf flags changed
            self._changed.set()
            return
        if desired is not None and previous == desired.id:
            self._note_left()
            if channel_id is None or self._settings.on_moved != "follow":
                self._count_disconnect()  # following a move is not losing the call
        if channel_id is None:
            if self._desired_id is not None:
                self._pending_disruption = _DISCONNECTED
                self._settle = True
                self._wake.set()
        elif desired is not None and channel_id == desired.id:
            self._mark_connected(channel_id)
        elif self._desired_id is not None:
            self._on_moved(channel_id)
        self._changed.set()
        self._emit()

    def _on_moved(self, channel_id: str) -> None:
        if self._settings.on_moved == "follow":
            log.info("Moved to another channel; following")
            self._spawn(self._follow(channel_id))
        else:
            log.info("Moved to another channel by Discord or a moderator; going back")
            self._pending_disruption = "moved to another channel"
            self._settle = True
            self._wake.set()

    async def _follow(self, channel_id: str) -> None:
        try:
            lookup = await lookup_channel(self._rest, channel_id)
        except VoiceError as exc:
            log.warning("Cannot follow the move (%s); going back instead", exc)
            self._pending_disruption = "moved to another channel"
            self._settle = True
            self._wake.set()
            return
        async with self._lock:
            self._desired_id = channel_id
            self._status = None
            self._apply_lookup(lookup)
            if self._actual_id == channel_id:
                self._mark_connected(channel_id)
        self._on_state_change()
        self._changed.set()
        self._emit()

    def _mark_connected(self, channel_id: str) -> None:
        recovered = self._recovering
        self._recovering = False
        now = self._clock()
        continuing = (
            self._call_channel == channel_id
            and self._started_at is not None
            and (self._left_at is None or now - self._left_at <= self._tuning.call_timer_grace)
        )
        if not continuing:
            self._started_at = now  # a new call: the timer starts from zero
        self._call_channel = channel_id
        self._left_at = None
        self._failures = 0
        self._next_attempt_at = 0.0
        self._pending_disruption = None
        self._last_refresh = asyncio.get_running_loop().time()
        desired = self._desired
        where = (
            f"**{desired.name}** in **{self._guild.name}**"
            if desired and self._guild
            else channel_id
        )
        log.info(
            "Connected to %s",
            where,
            # After a drop, the tally tells how many tries it took to get back.
            extra=event(
                "\U0001f50a Voice connected",
                "success",
                fields=self.stats.voice_fields() if recovered else (),
            ),
        )

    def _note_left(self) -> None:
        if self._left_at is None:
            self._left_at = self._clock()

    def _count_disconnect(self) -> None:
        """The account lost the call it was meant to be in: count it and start recovering."""
        self.stats.voice_disconnects += 1
        self._recovering = True

    def _drop_event(self, title: str, style: str, *, mention: bool = False) -> dict[str, Any]:
        """The webhook embed of a drop or a rejoin: the counters sit under the text."""
        return event(
            title,
            style,
            mention=self._user_id if mention else None,
            fields=self.stats.voice_fields(),
        )

    def _park(self, reason: str) -> None:
        log.error(
            "%s Staying online without a voice channel; use the join command to pick a new one.",
            reason,
            extra=event("\u274c Voice target lost", "error", mention=self._user_id),
        )
        self._desired_id = None
        self._desired = None
        self._status = None
        self._pending_disruption = None
        self._on_state_change()
        self._changed.set()

    # -- internals: repairing the voice state ---------------------------------------------------

    async def _reconcile(self) -> None:
        if self._desired_id is None or not self._gateway.ready.is_set():
            return
        if self._gateway.session_id != self._handled_session_id:
            return  # READY arrived but is not processed yet: we may not know everything
        loop = asyncio.get_running_loop()
        if self._desired is None:  # configured but not resolved yet
            if loop.time() < self._next_attempt_at:
                return
            if not await self._ensure_resolved():
                self._failures += 1
                self._schedule_retry()
                return
        desired = self._desired
        if desired is None:
            return
        if self._actual_id == desired.id:
            self._failures = 0
            self._announced_yield = False
            return
        if self.yielding:
            self._pending_disruption = None
            if not self._announced_yield:
                self._announced_yield = True
                log.info("Not rejoining while another session of this account is in voice")
            return
        self._announced_yield = False
        if loop.time() < max(self._cooldown_until, self._next_attempt_at):
            return
        if self._settle:
            # Give in-flight events a moment: when the user joins voice from another device,
            # Discord drops us and announces the other session right after.
            self._settle = False
            await asyncio.sleep(self._tuning.rejoin_delay)
            if (
                self._desired is not desired
                or self._actual_id == desired.id
                or self.yielding
                or not self._gateway.ready.is_set()
            ):
                return
        if (reason := self._pending_disruption) is not None:
            self._pending_disruption = None
            if self._record_disruption(reason):
                return
            if reason == _DISCONNECTED:
                log.warning(
                    "Disconnected from **%s** (kicked, dropped or the channel closed); rejoining.",
                    desired.name,
                    extra=self._drop_event("\U0001f50c Voice disconnected", "warn", mention=True),
                )
            else:
                log.warning(
                    "Rejoining after being %s",
                    reason,
                    extra=self._drop_event("\U0001f501 Rejoining voice", "warn"),
                )
        await self._attempt_join(desired)

    async def _attempt_join(self, desired: ChannelInfo) -> None:
        if self._recovering:
            self.stats.voice_reconnect_attempts += 1
        async with self._lock:
            if self._desired is not desired:
                return
            sent = await self._send_state()
        if sent and await self._wait_connected(self._tuning.confirm_timeout):
            return
        self._failures += 1
        delay = self._schedule_retry()
        message = (
            "Discord did not confirm joining %s; retrying in %.0fs "
            "(missing Connect permission, a full channel, or a connection problem)"
        )
        level = (
            logging.WARNING if self._failures <= 3 or self._failures % 10 == 0 else logging.DEBUG
        )
        log.log(
            level,
            message,
            desired.name,
            delay,
            extra=event(
                "\u26a0\ufe0f Join not confirmed",
                "warn",
                fields=self.stats.voice_fields() if self._recovering else (),
            ),
        )

    def _record_disruption(self, reason: str) -> bool:
        """Count a forced disconnect; start a cool-down if it keeps happening."""
        now = asyncio.get_running_loop().time()
        self._disruptions.append(now)
        while self._disruptions and now - self._disruptions[0] > self._tuning.flap_window:
            self._disruptions.popleft()
        if len(self._disruptions) < self._tuning.flap_limit:
            return False
        self._disruptions.clear()
        self._cooldown_until = now + self._tuning.flap_cooldown
        log.warning(
            "Voice keeps getting interrupted (latest: %s). Pausing auto-rejoin for %.0f minutes; "
            "use the join command to resume sooner.",
            reason,
            self._tuning.flap_cooldown / 60,
            extra=self._drop_event("\u23f8\ufe0f Auto-rejoin paused", "warn", mention=True),
        )
        return True

    def _schedule_retry(self) -> float:
        exponent = min(max(self._failures, 1) - 1, 30)
        delay = min(
            self._tuning.retry_backoff_max, self._tuning.retry_backoff_base * (1 << exponent)
        )
        self._next_attempt_at = asyncio.get_running_loop().time() + delay
        return delay

    async def _maybe_refresh(self) -> None:
        desired = self._desired
        if desired is None or self._actual_id != desired.id:
            return
        now = asyncio.get_running_loop().time()
        if now - self._last_refresh >= self._tuning.metadata_refresh_interval:
            self._last_refresh = now
            # Like ``refresh`` typed by hand: look everything up again and push the presence again
            # even if nothing changed, so it never goes stale.
            if await self.refresh_metadata(force=True):
                log.debug("Reloaded the channel and server details for the presence")

    async def _ensure_resolved(self) -> bool:
        if self._desired is not None:
            return True
        if self._desired_id is None:
            return False
        try:
            lookup = await lookup_channel(self._rest, self._desired_id)
        except VoiceError as exc:
            log.error(
                "Cannot use voice channel %s: %s",
                self._desired_id,
                exc,
                extra=event("\u274c Voice channel unavailable", "error"),
            )
            return False
        if self._desired_id == lookup.channel.id:
            self._apply_lookup(lookup)
        return True

    def _apply_lookup(self, lookup: ChannelLookup) -> None:
        self._desired = lookup.channel
        self._guild = lookup.guild
        if lookup.status_known:
            self._status = lookup.status

    async def _send_state(self) -> bool:
        desired = self._desired
        if desired is None:
            return False
        self._attempted_in_session = True
        return await self._gateway.send(
            OP_VOICE_STATE_UPDATE,
            {
                "guild_id": desired.guild_id,
                "channel_id": desired.id,
                # Like the Discord client: deafening implies muting.
                "self_mute": self.muted or self.deafened,
                "self_deaf": self.deafened,
            },
        )

    async def _push_flags(self) -> None:
        self._on_state_change()
        async with self._lock:
            desired = self._desired
            if desired is not None and self._actual_id == desired.id:
                await self._send_state()
            # Otherwise the new flags are simply used by the next join.

    async def _wait_connected(self, limit: float) -> bool:
        loop = asyncio.get_running_loop()
        deadline = loop.time() + limit
        while True:
            desired = self._desired
            if desired is not None and self._actual_id == desired.id:
                return True
            remaining = deadline - loop.time()
            if remaining <= 0:
                return False
            self._changed.clear()
            try:
                await asyncio.wait_for(self._changed.wait(), remaining)
            except TimeoutError:
                return False

    def _emit(self, *, force: bool = False) -> None:
        call = self.current_call()
        if force or call != self._last_emitted:
            self._last_emitted = call
            self._on_call_change(call)

    def _spawn(self, coro: Any) -> None:
        task: asyncio.Task[None] = asyncio.get_running_loop().create_task(coro)
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)
