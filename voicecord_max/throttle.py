"""Pacing for the AFK auto-reply: the cooldowns, caps and pauses that keep it from looking spammy.

Pure bookkeeping, no I/O. ``refusal`` says why a reply must not go out right now (or ``None``),
``record`` notes one that did, and ``trip`` pauses every reply after Discord pushed back. Every
number comes from ``AfkSettings``, which is built in: loosening it is how accounts get flagged.
"""

from __future__ import annotations

import math
import time
from collections import deque
from collections.abc import Callable

from .config import AfkSettings

#: Why a reply is refused. The three caps are the ones worth telling the owner about.
PAUSED = "paused"
PERSON = "person"
CHAT = "chat"
CAPS = ("minute", "hour", "day")

_MINUTE, _HOUR, _DAY = 60.0, 3600.0, 86400.0
_TIDY_AT = 200  # entries per table before the expired ones are swept out


class ReplyThrottle:
    """Decides whether an automatic reply may go out now.

    The clock is monotonic by default, so setting the system time back cannot cut a pause short.
    """

    def __init__(self, settings: AfkSettings, clock: Callable[[], float] = time.monotonic) -> None:
        self._settings = settings
        self._clock = clock
        self._person: dict[tuple[str, str], float] = {}  # (chat, person) -> last reply
        self._chat: dict[str, float] = {}  # shared chats: chat -> last reply, to anybody
        self._sent: deque[float] = deque()  # every reply of the last day
        self._paused_until = -math.inf
        self._trips = 0

    # -- asking ----------------------------------------------------------------------------------

    def refusal(self, chat: str, person: str, *, shared: bool) -> str | None:
        """Why a reply to *person* in *chat* must not go out now; ``None`` if it may.

        *shared* is a server channel or a group chat, where one reply serves everybody.
        """
        s = self._settings
        now = self._clock()
        if now < self._paused_until:
            return PAUSED
        last = self._person.get((chat, person))
        if last is not None and now - last < s.reply_cooldown:
            return PERSON
        if shared:
            last = self._chat.get(chat)
            if last is not None and now - last < s.channel_cooldown:
                return CHAT
        self._forget_old_replies(now)
        caps = (s.max_replies_per_minute, s.max_replies_per_hour, s.max_replies_per_day)
        for name, window, cap in zip(CAPS, (_MINUTE, _HOUR, _DAY), caps, strict=True):
            if sum(1 for sent in self._sent if now - sent < window) >= cap:
                return name
        return None

    def gap_remaining(self) -> float:
        """Seconds still to wait so that two replies are never closer than ``min_gap``."""
        if not self._sent:
            return 0.0
        wait = self._sent[-1] + self._settings.min_gap - self._clock()
        return min(max(wait, 0.0), self._settings.min_gap)  # never more, whatever the clock does

    def paused_for(self) -> float:
        """Seconds left of a pause after Discord pushed back (``0`` when replies are allowed)."""
        return max(self._paused_until - self._clock(), 0.0)

    # -- telling ---------------------------------------------------------------------------------

    def record(self, chat: str, person: str, *, shared: bool) -> None:
        """A reply went out. A good reply also ends the escalation of the pauses."""
        now = self._clock()
        self._person[(chat, person)] = now
        if shared:
            self._chat[chat] = now
        self._forget_old_replies(now)
        self._sent.append(now)
        self._trips = 0
        if len(self._person) > _TIDY_AT or len(self._chat) > _TIDY_AT:
            self._person = {
                key: when
                for key, when in self._person.items()
                if now - when < self._settings.reply_cooldown
            }
            self._chat = {
                key: when
                for key, when in self._chat.items()
                if now - when < self._settings.channel_cooldown
            }

    def trip(self) -> float:
        """Discord pushed back: stop all replies for a while; returns the pause in seconds.

        The first pause is ``pause_base``; each one that follows without a good reply in between
        is twice as long, up to ``pause_max``.
        """
        s = self._settings
        pause = min(s.pause_base * (1 << min(self._trips, 30)), s.pause_max)
        self._trips += 1
        self._paused_until = self._clock() + pause
        return pause

    def forget_cooldowns(self) -> None:
        """A new AFK note starts afresh for everybody; the caps and the pause stay as they are."""
        self._person.clear()
        self._chat.clear()

    def _forget_old_replies(self, now: float) -> None:
        while self._sent and now - self._sent[0] >= _DAY:
            self._sent.popleft()
