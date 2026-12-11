"""Non-blocking delivery of log events to a Discord webhook."""

from __future__ import annotations

import asyncio
import contextlib
import logging
import re
import threading
from collections import deque
from collections.abc import Sequence
from datetime import UTC, datetime
from typing import Any

import aiohttp

from .config import Secret
from .logging_setup import WEBHOOK_LOGGER
from .redact import Redactor
from .utils import truncate

log = logging.getLogger(WEBHOOK_LOGGER)

_COLORS = {
    "success": 0x57F287,
    "info": 0x5865F2,
    "warn": 0xFAA61A,
    "error": 0xED4245,
    "debug": 0x99AAB5,
}
_DEFAULT_TITLES = {
    "success": "\u2705 OK",
    "info": "\u2139\ufe0f Info",
    "warn": "\u26a0\ufe0f Warning",
    "error": "\u274c Error",
    "debug": "\U0001f41b Debug",
}
_EMBEDS_PER_MESSAGE = 10
_MAX_CHARS_PER_MESSAGE = 5000  # Discord allows 6000 across all embeds of one message
_MAX_DESCRIPTION = 1800
_MAX_FIELDS = 10
_MAX_FIELD_NAME = 256
_MAX_FIELD_VALUE = 1024
_BLANK = "\u200b"  # Discord refuses an empty field name or value; this shows as nothing
_USER_ID = re.compile(r"\d{15,21}")


def _style_for(level: int) -> str:
    if level >= logging.ERROR:
        return "error"
    if level >= logging.WARNING:
        return "warn"
    if level >= logging.INFO:
        return "info"
    return "debug"


def _embed_size(embed: dict[str, Any]) -> int:
    """The characters Discord counts towards its limit for one message (6000 for all embeds)."""
    size = len(embed["title"]) + len(embed["description"]) + len(embed["footer"]["text"])
    size += len(embed.get("author", {}).get("name", ""))
    return size + sum(len(f["name"]) + len(f["value"]) for f in embed.get("fields", ()))


class WebhookSink:
    """Queues embeds and posts them in batches, honouring Discord's rate limits."""

    def __init__(
        self,
        session: aiohttp.ClientSession,
        url: Secret,
        *,
        username: str,
        redactor: Redactor,
        avatar_url: str | None = None,
        batch_window: float = 0.5,
        max_pending: int = 100,
    ) -> None:
        self._session = session
        self._url = url
        self._username = username
        self._avatar_url = avatar_url
        self._owner: str | None = None
        self._redact = redactor
        self._batch_window = batch_window
        self._max_pending = max_pending
        self._pending: deque[tuple[dict[str, Any], str | None]] = deque()
        self._dropped = 0
        self._wakeup = asyncio.Event()
        self._closed = False
        self._disabled = False
        self._task: asyncio.Task[None] | None = None
        self._loop: asyncio.AbstractEventLoop | None = None
        self._thread_id = threading.get_ident()

    def start(self) -> None:
        self._loop = asyncio.get_running_loop()
        self._task = self._loop.create_task(self._run(), name="webhook-sink")

    async def stop(self, grace: float = 5.0) -> None:
        """Flush what is queued (best effort, for up to *grace* seconds) and stop."""
        self._closed = True
        self._wakeup.set()
        if self._task is not None:
            with contextlib.suppress(TimeoutError, asyncio.CancelledError):
                await asyncio.wait_for(self._task, grace)

    def set_owner(self, name: str | None) -> None:
        """Show whose account this is at the top of every message queued from now on."""
        self._owner = name.strip() or None if name else None

    def submit(
        self,
        *,
        level: int,
        title: str | None,
        style: str | None,
        text: str,
        mention: str | None = None,
        fields: Sequence[tuple[str, str]] = (),
        inline_fields: bool = True,
    ) -> None:
        """Queue one event. Safe to call from any thread; never blocks.

        *mention* is a user ID to ping with this event; anything but digits is ignored, so a log
        line can never turn into an ``@everyone``. *fields* are labelled blocks under the text.
        """
        style = style if style in _COLORS else _style_for(level)
        user = mention if mention is not None and _USER_ID.fullmatch(mention) else None
        embed = self._embed(
            title or _DEFAULT_TITLES[style], text, style, fields=fields, inline=inline_fields
        )
        if threading.get_ident() == self._thread_id:
            self._enqueue(embed, user)
        elif self._loop is not None:
            self._loop.call_soon_threadsafe(self._enqueue, embed, user)

    def _embed(
        self,
        title: str,
        text: str,
        style: str,
        *,
        fields: Sequence[tuple[str, str]] = (),
        inline: bool = True,
    ) -> dict[str, Any]:
        """One embed, with every text redacted and the whole kept inside Discord's limits."""
        embed: dict[str, Any] = {
            "title": truncate(self._redact(title), 256),
            "description": truncate(self._redact(text), _MAX_DESCRIPTION),
            "color": _COLORS[style],
            "timestamp": datetime.now(UTC).isoformat(),
            "footer": {"text": "Voicecord Max"},
        }
        if self._owner:
            embed["author"] = {"name": truncate(self._redact(f"Owner: {self._owner}"), 256)}
        budget = _MAX_CHARS_PER_MESSAGE - _embed_size(embed)
        blocks: list[dict[str, Any]] = []
        for raw_name, raw_value in fields[:_MAX_FIELDS]:
            name = truncate(self._redact(raw_name), _MAX_FIELD_NAME) or _BLANK
            value = truncate(self._redact(raw_value), _MAX_FIELD_VALUE) or _BLANK
            if len(name) + len(value) > budget:
                value = truncate(value, budget - len(name))
                if len(value) < 2:  # nothing useful fits any more
                    break
            blocks.append({"name": name, "value": value, "inline": inline})
            budget -= len(name) + len(value)
        if blocks:
            embed["fields"] = blocks
        return embed

    def _enqueue(self, embed: dict[str, Any], mention: str | None) -> None:
        if self._closed or self._disabled:
            return
        if len(self._pending) >= self._max_pending:
            self._pending.popleft()
            self._dropped += 1
        self._pending.append((embed, mention))
        self._wakeup.set()

    async def _run(self) -> None:
        while True:
            await self._wakeup.wait()
            self._wakeup.clear()
            if not self._closed:
                await asyncio.sleep(self._batch_window)  # let a burst of events pile up
            while self._pending or self._dropped:
                batch, mentions = self._take_batch()
                if self._disabled:
                    return
                await self._post(batch, mentions)
            if self._closed:
                return

    def _take_batch(self) -> tuple[list[dict[str, Any]], list[str]]:
        batch: list[dict[str, Any]] = []
        mentions: list[str] = []
        used = 0
        if self._dropped:
            notice = self._embed(
                _DEFAULT_TITLES["warn"],
                f"{self._dropped} log message(s) were dropped (too many at once).",
                "warn",
            )
            self._dropped = 0
            batch.append(notice)
            used += _embed_size(notice)
        while self._pending and len(batch) < _EMBEDS_PER_MESSAGE:
            size = _embed_size(self._pending[0][0])
            if batch and used + size > _MAX_CHARS_PER_MESSAGE:
                break
            embed, mention = self._pending.popleft()
            batch.append(embed)
            if mention is not None and mention not in mentions:
                mentions.append(mention)
            used += size
        return batch, mentions

    async def _post(self, embeds: list[dict[str, Any]], mentions: list[str]) -> None:
        payload: dict[str, Any] = {
            "username": self._username,
            "embeds": embeds,
            # A log line pings nobody, except the owner when an event asks for it.
            "allowed_mentions": {"parse": [], "users": mentions} if mentions else {"parse": []},
        }
        if self._avatar_url:
            payload["avatar_url"] = self._avatar_url
        if mentions:
            payload["content"] = " ".join(f"<@{user}>" for user in mentions)
        for attempt in range(4):
            try:
                async with self._session.post(
                    self._url.reveal(), json=payload, timeout=aiohttp.ClientTimeout(total=15)
                ) as response:
                    status = response.status
                    if status in (200, 204):
                        return
                    if status == 429:
                        await asyncio.sleep(min(await _retry_after(response), 30.0))
                        continue
                    if status in (401, 403, 404):
                        self._disabled = True
                        self._pending.clear()
                        log.error("Webhook rejected (HTTP %s); webhook logging is now off", status)
                        return
                    if status >= 500:
                        await asyncio.sleep(2**attempt)
                        continue
                    log.warning(
                        "Webhook returned HTTP %s; dropped %d message(s)", status, len(embeds)
                    )
                    return
            except (aiohttp.ClientError, TimeoutError) as exc:
                log.debug("Webhook request failed: %s", type(exc).__name__)
                await asyncio.sleep(2**attempt)
        log.warning("Could not deliver %d log message(s) to the webhook", len(embeds))


async def _retry_after(response: aiohttp.ClientResponse) -> float:
    try:
        body = await response.json(content_type=None)
        return max(float(body["retry_after"]), 0.1)
    except (aiohttp.ClientError, ValueError, KeyError, TypeError):
        return max(float(response.headers.get("Retry-After", "1") or 1), 0.1)
