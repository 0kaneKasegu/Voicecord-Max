"""AFK: a note that is sent back automatically to anyone who writes to you or mentions you.

``vc!afk set status: gone for a day`` turns it on, ``vc!afk clear`` turns it off (not before the
30-second grace period is over). While it is on, and the auto-reply switch is on, a message that

* is a direct message to this account, or
* mentions this account by name (in a server or a group chat)

gets one short, clearly labelled answer. Discord flags accounts that answer instantly and in
bulk, so the answer is paced the way a person would send it:

* it waits a random few seconds, shows "typing..." for a moment, and only then sends;
* one person gets it at most once an hour, a server or group chat at most once per quarter of an
  hour, no two answers go out less than 20 seconds apart, and there are caps per minute, hour and
  day however many people write (``throttle.py``, with the numbers in ``AfkSettings``);
* it is dropped if you write in that chat yourself, or if the message is already old by then;
* when Discord pushes back (a rate limit, or an error that says the account is restricted) every
  answer stops for a while, and the pause grows each time it happens again.

It is never sent to bots, webhooks, ``@everyone`` / role pings, system messages, message requests
or other automatic replies, and it cannot ping anybody.
"""

from __future__ import annotations

import asyncio
import logging
import math
import random
import time
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass
from functools import partial
from typing import Any

from .config import AfkSettings
from .logging_setup import event
from .rest import REST_ERRORS, DiscordHTTPError, DiscordREST, Forbidden, NotFound
from .store import AfkRecord
from .throttle import CAPS, ReplyThrottle
from .utils import format_duration, truncate

log = logging.getLogger(__name__)

#: Every automatic reply ends with this, so two copies of this tool never answer each other.
AUTO_REPLY_MARK = "This is an automatic reply."

_MESSAGE_TYPES = frozenset({0, 19})  # a normal message, or a reply
_DM, _GROUP_DM = 1, 3
_CHAT_TTL = 600.0  # how long what we learned about a direct message chat is trusted
_BLOCKED_TTL = 3600.0  # how long a chat that refused our reply is left alone
_MAX_REMEMBERED = 1000
_LIMIT_NOTICE_EVERY = 600.0  # the "limit reached" notice is sent at most this often
#: Discord's own codes for "this account is restricted": 40002 needs verification, 40003 is
#: "opening direct messages too fast", 40004 is "sending messages is temporarily disabled".
_ACCOUNT_CODES = frozenset({40002, 40003, 40004})


@dataclass(frozen=True, slots=True)
class _Chat:
    replyable: bool  # a direct or group message that is not a message request
    group: bool


def clean_message(text: str, limit: int) -> str:
    """One line of text, at most *limit* characters; raises ``ValueError`` if it is longer."""
    text = " ".join(text.split())
    if len(text) > limit:
        raise ValueError(f"The AFK text can be at most {limit} characters (yours has {len(text)}).")
    return text


def _within(now: float, then: float | None, window: float) -> bool:
    """Whether *then* is less than *window* seconds ago (a clock set back counts as long ago)."""
    return then is not None and 0 <= now - then < window


class AfkManager:
    def __init__(
        self,
        *,
        rest: DiscordREST,
        settings: AfkSettings,
        user_id: str,
        auto_reply: bool,
        afk: AfkRecord | None,
        on_state_change: Callable[[], None],
        clock: Callable[[], float] = time.time,
        throttle: ReplyThrottle | None = None,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
        rng: random.Random | None = None,
    ) -> None:
        self._rest = rest
        self._settings = settings
        self._user_id = user_id
        self._on_state_change = on_state_change
        self._clock = clock
        self._sleep = sleep
        self._rng = rng if rng is not None else random.Random()
        # The caps and pauses live in the throttle. The application hands in one that outlives a
        # restart of the worker, so a restart is not a way around them.
        self._throttle = throttle if throttle is not None else ReplyThrottle(settings, clock=clock)
        self.auto_reply = auto_reply
        self._afk = afk

        self._lock = asyncio.Lock()  # replies go out one at a time
        self._tasks: set[asyncio.Task[None]] = set()
        self._waiting: dict[str, asyncio.Task[None]] = {}  # chat -> the reply about to go out
        self._owner_seen: dict[str, float] = {}  # chat -> when you last wrote there
        self._chats: dict[str, tuple[_Chat, float]] = {}
        self._blocked: dict[str, float] = {}  # chat -> when it refused us
        self._warned_limit_at: float | None = None

    # -- state ---------------------------------------------------------------------------------

    @property
    def afk(self) -> AfkRecord | None:
        return self._afk

    @property
    def clear_grace(self) -> float:
        """Seconds after setting AFK during which it cannot be cleared."""
        return self._settings.clear_grace

    def seconds_until_clearable(self) -> float:
        """How long ``clear`` is still refused after the AFK note was set (0 when allowed)."""
        if self._afk is None:
            return 0.0
        # A clock that was set back must not make the wait longer than the grace period.
        elapsed = max(self._clock() - self._afk.since, 0.0)
        return max(self._settings.clear_grace - elapsed, 0.0)

    def set(self, message: str) -> AfkRecord:
        """Turn AFK on (or replace the note, which restarts the grace period)."""
        text = clean_message(message, self._settings.max_message_length)
        self._afk = AfkRecord(message=text, since=self._clock())
        self._start_afresh()
        self._on_state_change()
        return self._afk

    def clear(self) -> bool:
        """Turn AFK off. Returns ``False`` if it was not on; refuses during the grace period."""
        if self._afk is None:
            return False
        if (wait := self.seconds_until_clearable()) > 0:
            raise ValueError(f"AFK was set a moment ago; it can be cleared in {math.ceil(wait)} s.")
        self._afk = None
        self._start_afresh()
        self._cancel_waiting()
        self._on_state_change()
        return True

    def set_auto_reply(self, enabled: bool) -> None:
        self.auto_reply = enabled
        if not enabled:
            self._cancel_waiting()
        self._on_state_change()

    def describe(self) -> str:
        reply = "on" if self.auto_reply else "off"
        if self.auto_reply and (wait := self._throttle.paused_for()) > 0:
            reply += f" (paused for {format_duration(wait)}, Discord pushed back)"
        if self._afk is None:
            return f"afk: off\nafk auto-reply: {reply}"
        note = f": {self._afk.message}" if self._afk.message else ""
        return f"afk: on{note} (since <t:{int(self._afk.since)}:R>)\nafk auto-reply: {reply}"

    def reply_text(self) -> str:
        """What people get to read while AFK is on."""
        afk = self._afk
        if afk is None:
            return ""
        note = f": {afk.message}" if afk.message else ""
        return f"I'm AFK{note} (since <t:{int(afk.since)}:R>). {AUTO_REPLY_MARK}"

    def _start_afresh(self) -> None:
        """A new note, or none: everybody may be told again. The caps and any pause stay."""
        self._throttle.forget_cooldowns()
        self._owner_seen.clear()

    def _cancel_waiting(self) -> None:
        """Drop every answer that has not gone out yet."""
        for task in self._waiting.values():
            task.cancel()
        self._waiting.clear()

    # -- incoming messages ---------------------------------------------------------------------

    def wants(self, message: Mapping[str, Any]) -> bool:
        """A cheap test of a ``MESSAGE_CREATE`` payload; ``True`` means "worth a closer look"."""
        if self._afk is None or not self.auto_reply:
            return False
        author = message.get("author")
        if not isinstance(author, dict) or author.get("bot"):
            return False
        if str(author.get("id")) == self._user_id or message.get("webhook_id"):
            return False
        if message.get("type", 0) not in _MESSAGE_TYPES:
            return False
        content = message.get("content")
        if isinstance(content, str) and content.rstrip().endswith(AUTO_REPLY_MARK):
            return False  # somebody else's automatic reply: never answer a machine
        if message.get("guild_id") is None:
            return True  # a direct or group message; the reply task works out which
        # A ping of everybody is not a message to you, even when your name is in the list too.
        return not message.get("mention_everyone") and self._mentions_me(message)

    def on_message(self, message: Mapping[str, Any]) -> None:
        """Handle a ``MESSAGE_CREATE`` payload. Returns at once; a task does the waiting."""
        channel_id = str(message.get("channel_id") or "")
        if not channel_id:
            return
        if self._from_owner(message):
            self._owner_wrote(channel_id, message)
            return
        message_id = str(message.get("id") or "")
        if not message_id or not self.wants(message):
            return
        if channel_id in self._waiting:
            return  # an answer for this chat is already on its way; one is enough
        if len(self._tasks) >= self._settings.max_pending:
            log.debug("Too many AFK replies are waiting; skipping one")
            return
        task = asyncio.get_running_loop().create_task(self._reply(dict(message), self._clock()))
        self._tasks.add(task)
        task.add_done_callback(partial(self._finished, channel_id))

    async def close(self) -> None:
        self._cancel_waiting()
        for task in list(self._tasks):
            task.cancel()
        await asyncio.gather(*self._tasks, return_exceptions=True)

    def _finished(self, channel_id: str, task: asyncio.Task[None]) -> None:
        self._tasks.discard(task)
        if self._waiting.get(channel_id) is task:
            del self._waiting[channel_id]
        if not task.cancelled() and (error := task.exception()) is not None:
            log.error("An AFK reply failed unexpectedly: %s", error)

    def _from_owner(self, message: Mapping[str, Any]) -> bool:
        author = message.get("author")
        return isinstance(author, dict) and str(author.get("id")) == self._user_id

    def _owner_wrote(self, channel_id: str, message: Mapping[str, Any]) -> None:
        """You are in that chat yourself: an answer on its way there is not needed any more."""
        content = message.get("content")
        if isinstance(content, str) and content.rstrip().endswith(AUTO_REPLY_MARK):
            return  # our own answer, coming back through the gateway
        if len(self._owner_seen) >= _MAX_REMEMBERED:
            self._owner_seen.clear()
        self._owner_seen[channel_id] = self._clock()
        if (task := self._waiting.pop(channel_id, None)) is not None:
            task.cancel()

    # -- replying ------------------------------------------------------------------------------

    async def _reply(self, message: dict[str, Any], arrived: float) -> None:
        channel_id = str(message["channel_id"])
        message_id = str(message["id"])
        author = message["author"]
        author_id = str(author["id"])
        guild_id = str(message["guild_id"]) if message.get("guild_id") else None

        def skip_reason(*, shared: bool) -> str | None:
            return self._skip_reason(channel_id, author_id, shared=shared, arrived=arrived)

        if (reason := skip_reason(shared=guild_id is not None)) is not None:
            log.debug("Not answering a message: %s", reason)
            return
        group = False
        if guild_id is None:
            chat = await self._chat(channel_id)
            if chat is None or not chat.replyable:
                return
            if chat.group and not self._mentions_me(message):
                return
            group = chat.group
        shared = guild_id is not None or group  # one answer serves everybody in the chat

        # From here on the answer is on its way. Only now does it hold the place of its chat: a
        # message that ends up not worth an answer must not push out the one that comes next.
        me = asyncio.current_task()
        if me is None or channel_id in self._waiting:
            return  # an answer for this chat is already on its way; one is enough
        self._waiting[channel_id] = me
        await self._wait(self._settings.reply_delay)  # read it, think about it
        async with self._lock:
            if (reason := skip_reason(shared=shared)) is not None:
                log.debug("Not answering a message after waiting: %s", reason)
                return
            if (gap := self._throttle.gap_remaining()) > 0:
                await self._sleep(gap)  # never two answers close together
            if not await self._show_typing(channel_id):
                return
            await self._wait(self._settings.typing_time)
            if (reason := skip_reason(shared=shared)) is not None:
                log.debug("Not answering a message after typing: %s", reason)
                return
            try:
                await self._rest.send_message(
                    channel_id,
                    self.reply_text(),
                    reply_to=message_id if shared else None,
                    patient=False,  # on a rate limit nobody is waiting for this: stop instead
                )
            except REST_ERRORS as exc:
                if not self._push_back(channel_id, exc):
                    log.warning("Could not send the AFK reply: %s", exc)
                return
            self._throttle.record(channel_id, author_id, shared=shared)
        name = str(author.get("global_name") or author.get("username") or author_id)
        place = "a direct message" if guild_id is None and not group else "a chat with a mention"
        link = f"https://discord.com/channels/{guild_id or '@me'}/{channel_id}/{message_id}"
        log.info(
            "Answered %s in %s: %s",
            truncate(name, 64),
            place,
            link,
            extra=event("\U0001f4a4 AFK auto-reply sent", "info"),
        )

    async def _wait(self, span: tuple[float, float]) -> None:
        """Sleep for a random time between the two numbers."""
        delay = self._rng.uniform(*span)
        if delay > 0:
            await self._sleep(delay)

    async def _show_typing(self, channel_id: str) -> bool:
        """Show "typing..." in the chat. ``False``: Discord said no, so nothing is sent."""
        try:
            await self._rest.trigger_typing(channel_id)
        except REST_ERRORS as exc:
            if self._push_back(channel_id, exc):
                return False
            log.debug("Could not show the typing indicator: %s", exc)  # only for show: go on
        return True

    def _skip_reason(
        self, channel_id: str, author_id: str, *, shared: bool, arrived: float
    ) -> str | None:
        """Why the answer must not go out (any more); ``None`` if it still may."""
        now = self._clock()
        if self._afk is None or not self.auto_reply:
            return "switched off"
        if now - arrived > self._settings.max_wait:
            return "too old"
        if _within(now, self._owner_seen.get(channel_id), self._settings.owner_active_window):
            return "you wrote in that chat yourself"
        if _within(now, self._blocked.get(channel_id), _BLOCKED_TTL):
            return "that chat refused an answer"
        reason = self._throttle.refusal(channel_id, author_id, shared=shared)
        if reason in CAPS:
            self._warn_cap(reason)
        return reason

    def _push_back(self, channel_id: str, exc: Exception) -> bool:
        """React to Discord saying no. ``True``: it was a no, and the answer is given up.

        A rate limit or an error about the account itself pauses every answer; a refusal from one
        chat only leaves that chat alone. Anything else (a network hiccup, a server error) says
        nothing about this account.
        """
        if not isinstance(exc, DiscordHTTPError):
            return False
        if exc.status == 429 or exc.code in _ACCOUNT_CODES:
            self._pause(exc)
            return True
        if isinstance(exc, Forbidden | NotFound):
            self._block(channel_id)
            log.debug("Not allowed to answer in a chat: %s", exc)
            return True
        return False

    def _pause(self, exc: DiscordHTTPError) -> None:
        pause = self._throttle.trip()
        log.warning(
            "Discord pushed back (%s). No automatic AFK replies for the next %s; "
            "they start again by themselves.",
            exc,
            format_duration(pause),
            extra=event("\u23f8\ufe0f AFK auto-reply paused", "warn", mention=self._user_id),
        )

    def _block(self, channel_id: str) -> None:
        now = self._clock()
        if len(self._blocked) >= _MAX_REMEMBERED:
            self._blocked = {
                k: t for k, t in self._blocked.items() if _within(now, t, _BLOCKED_TTL)
            }
            if len(self._blocked) >= _MAX_REMEMBERED:
                self._blocked.clear()
        self._blocked[channel_id] = now

    def _warn_cap(self, cap: str) -> None:
        now = self._clock()
        if _within(now, self._warned_limit_at, _LIMIT_NOTICE_EVERY):
            return
        self._warned_limit_at = now
        s = self._settings
        limit = {
            "minute": s.max_replies_per_minute,
            "hour": s.max_replies_per_hour,
            "day": s.max_replies_per_day,
        }[cap]
        log.warning(
            "Reached the limit of %d automatic AFK replies per %s; the others are skipped",
            limit,
            cap,
            extra=event("\u26a0\ufe0f AFK auto-reply limit", "warn"),
        )

    def _mentions_me(self, message: Mapping[str, Any]) -> bool:
        mentions = message.get("mentions")
        return isinstance(mentions, list) and any(
            isinstance(user, dict) and str(user.get("id")) == self._user_id for user in mentions
        )

    async def _chat(self, channel_id: str) -> _Chat | None:
        """What kind of direct chat this is (cached); ``None`` if Discord cannot tell us."""
        now = self._clock()
        cached = self._chats.get(channel_id)
        if cached is not None and now - cached[1] < _CHAT_TTL:
            return cached[0]
        try:
            data = await self._rest.get_channel(channel_id)
        except REST_ERRORS as exc:
            log.debug("Could not look up chat %s: %s", channel_id, exc)
            return None
        kind = data.get("type")
        request = bool(data.get("is_message_request") or data.get("is_spam"))
        chat = _Chat(replyable=kind in (_DM, _GROUP_DM) and not request, group=kind == _GROUP_DM)
        if len(self._chats) >= _MAX_REMEMBERED:
            self._chats.clear()
        self._chats[channel_id] = (chat, now)
        return chat
