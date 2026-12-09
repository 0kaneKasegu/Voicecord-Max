"""Small, dependency-free helpers shared by the other modules."""

from __future__ import annotations

import random
import re
import string
from collections.abc import Collection

_SNOWFLAKE = r"\d{15,21}"
_CHANNEL_PATTERNS = (
    re.compile(rf"^<#({_SNOWFLAKE})>$"),
    re.compile(rf"^({_SNOWFLAKE})$"),
    re.compile(
        r"^https?://(?:(?:ptb|canary)\.)?discord(?:app)?\.com/channels/"
        rf"(?:@me|{_SNOWFLAKE})/({_SNOWFLAKE})(?:/{_SNOWFLAKE})?/?(?:[?#].*)?$"
    ),
)


def parse_channel_ref(text: str) -> str | None:
    """Return the channel ID in *text*: a bare ID, a ``<#id>`` mention or a channel link."""
    candidate = text.strip()
    for pattern in _CHANNEL_PATTERNS:
        if match := pattern.match(candidate):
            return match.group(1)
    return None


def truncate(text: str, limit: int) -> str:
    """Shorten *text* to at most *limit* characters, marking the cut with an ellipsis."""
    if len(text) <= limit:
        return text
    if limit <= 0:
        return ""
    return text[: limit - 1].rstrip() + "\u2026"


def format_duration(seconds: float) -> str:
    """``93784`` -> ``1d 2h 3m``; anything under a minute is shown in seconds."""
    total = max(int(seconds), 0)
    days, rest = divmod(total, 86400)
    hours, rest = divmod(rest, 3600)
    minutes, secs = divmod(rest, 60)
    parts = [
        f"{value}{unit}" for value, unit in ((days, "d"), (hours, "h"), (minutes, "m")) if value
    ]
    return " ".join(parts) or f"{secs}s"


def validate_template(template: str, allowed: Collection[str], *, label: str) -> None:
    """Raise ``ValueError`` unless *template* only uses plain ``{name}`` placeholders."""
    try:
        parsed = list(string.Formatter().parse(template))
    except ValueError as exc:
        raise ValueError(f"{label}: {exc}") from exc
    for _, field_name, _, _ in parsed:
        if field_name is not None and field_name not in allowed:
            choices = ", ".join("{" + name + "}" for name in sorted(allowed))
            raise ValueError(f"{label}: unknown placeholder {{{field_name}}} (use {choices})")


class Backoff:
    """Exponential backoff with jitter: base, 2*base, 4*base ... capped at *maximum*."""

    def __init__(self, base: float, maximum: float, jitter: float = 0.2) -> None:
        self._base = base
        self._maximum = maximum
        self._jitter = jitter
        self._attempt = 0

    def next(self) -> float:
        delay = min(self._maximum, self._base * (1 << min(self._attempt, 30)))
        self._attempt += 1
        return delay * random.uniform(1 - self._jitter, 1 + self._jitter)

    def reset(self) -> None:
        self._attempt = 0
