"""AFK: a note that is sent back automatically to anyone who writes to you or mentions you.

``vc!afk set status: gone for a day`` turns it on, ``vc!afk clear`` turns it off (not before the
30-second grace period is over). While it is on, and the auto-reply switch is on, a message that

* is a direct message to this account, or
* mentions this account by name (in a server or a group chat)

gets one short, clearly labelled answer. To keep this harmless the answer is never sent to bots,
webhooks, ``@everyone`` / role pings, system messages, message requests or other automatic replies,
it cannot ping anybody, it is sent at most once per person and chat every few minutes, and there is
a global cap per minute.
"""

from __future__ import annotations

import asyncio
import logging
import math
import time
from collections import deque
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Any

from .config import AfkSettings
from .logging_setup import event
from .rest import REST_ERRORS, DiscordREST, Forbidden, NotFound
from .store import AfkRecord
from .utils import truncate

log = logging.getLogger(__name__)

#: Every automatic reply ends with this, so two copies of this tool never answer each other.
AUTO_REPLY_MARK = "This is an automatic reply."

_MAX_QUEUED = 10  # replies waiting for their turn; more than that is a flood
_MESSAGE_TYPES = frozenset({0, 19})  # a normal message, or a reply
_DM, _GROUP_DM = 1, 3
_CHAT_TTL = 600.0  # how long what we learned about a direct message chat is trusted
_BLOCKED_TTL = 3600.0  # how long a chat that refused our reply is left alone
_MAX_REMEMBERED = 1000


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
    ) -> None:
        self._rest = rest
        self._settings = settings
        self._user_id = user_id
        self._on_state_change = on_state_change
        self._clock = clock
        self.auto_reply = auto_reply
        self._afk = afk

        self._lock = asyncio.Lock()  # replies go out one at a time
        self._tasks: set[asyncio.Task[None]] = set()
        self._replied: dict[tuple[str, str], float] = {}  # (chat, person) -> when we answered
        self._recent: deque[float] = deque()  # when the latest replies went out
        self._chats: dict[str, tuple[_Chat, float]] = {}
        self._blocked: dict[str, float] = {}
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
        self._replied.clear()
        self._on_state_change()
        return self._afk

    def clear(self) -> bool:
        """Turn AFK off. Returns ``False`` if it was not on; refuses during the grace period."""
        if self._afk is None:
            return False
        if (wait := self.seconds_until_clearable()) > 0:
            raise ValueError(f"AFK was set a moment ago; it can be cleared in {math.ceil(wait)} s.")
        self._afk = None
        self._replied.clear()
        self._on_state_change()
        return True

    def set_auto_reply(self, enabled: bool) -> None:
        self.auto_reply = enabled
        self._on_state_change()

    def describe(self) -> str:
        reply = "on" if self.auto_reply else "off"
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
            return True  # a direct or group message; on_message works out which
        return self._mentions_me(message)

    def on_message(self, message: Mapping[str, Any]) -> None:
        """Answer a ``MESSAGE_CREATE`` payload if it qualifies. Returns at once; a task works."""
        if not self.wants(message):
            return
        channel_id = str(message.get("channel_id") or "")
        message_id = str(message.get("id") or "")
        if not channel_id or not message_id:
            return
        if len(self._tasks) >= _MAX_QUEUED:
            log.debug("Too many AFK replies are waiting; skipping one")
            return
        task = asyncio.get_running_loop().create_task(self._reply(dict(message)))
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    async def close(self) -> None:
        for task in list(self._tasks):
            task.cancel()
        await asyncio.gather(*self._tasks, return_exceptions=True)

    # -- replying ------------------------------------------------------------------------------

    async def _reply(self, message: dict[str, Any]) -> None:
        channel_id = str(message["channel_id"])
        message_id = str(message["id"])
        author = message["author"]
        author_id = str(author["id"])
        guild_id = str(message["guild_id"]) if message.get("guild_id") else None
        async with self._lock:
            now = self._clock()
            if self._afk is None or not self.auto_reply:
                return
            if (last := self._replied.get((channel_id, author_id))) is not None and (
                now - last < self._settings.reply_cooldown
            ):
                return
            if (blocked := self._blocked.get(channel_id)) is not None and (
                now - blocked < _BLOCKED_TTL
            ):
                return
            group = False
            if guild_id is None:
                chat = await self._chat(channel_id)
                if chat is None or not chat.replyable:
                    return
                if chat.group and not self._mentions_me(message):
                    return
                group = chat.group
            if self._afk is None or not self.auto_reply:
                return  # switched off while the chat was being looked up
            if not self._under_the_limit(now):
                return
            self._remember(channel_id, author_id, now)
            try:
                await self._rest.send_message(
                    channel_id,
                    self.reply_text(),
                    reply_to=message_id if guild_id is not None or group else None,
                )
            except (Forbidden, NotFound) as exc:
                self._blocked[channel_id] = now
                log.debug("Not allowed to answer in chat %s: %s", channel_id, exc)
                return
            except REST_ERRORS as exc:
                log.warning("Could not send the AFK reply: %s", exc)
                return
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

    def _mentions_me(self, message: Mapping[str, Any]) -> bool:
        mentions = message.get("mentions")
        return isinstance(mentions, list) and any(
            isinstance(user, dict) and str(user.get("id")) == self._user_id for user in mentions
        )

    def _under_the_limit(self, now: float) -> bool:
        while self._recent and now - self._recent[0] >= 60.0:
            self._recent.popleft()
        if len(self._recent) < self._settings.max_replies_per_minute:
            return True
        if self._warned_limit_at is None or now - self._warned_limit_at > 600.0:
            self._warned_limit_at = now
            log.warning(
                "More than %d AFK replies in a minute; skipping the rest until it calms down",
                self._settings.max_replies_per_minute,
                extra=event("\u26a0\ufe0f AFK auto-reply limit", "warn"),
            )
        return False

    def _remember(self, channel_id: str, author_id: str, now: float) -> None:
        if len(self._replied) >= _MAX_REMEMBERED:
            horizon = self._settings.reply_cooldown
            self._replied = {k: t for k, t in self._replied.items() if now - t < horizon}
        self._replied[(channel_id, author_id)] = now
        self._recent.append(now)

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
