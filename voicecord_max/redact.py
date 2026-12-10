"""Scrubbing of secrets from anything that might be logged or sent to a webhook."""

from __future__ import annotations

import re
from collections.abc import Iterable

MASK = "[redacted]"

# Defence in depth: even a secret we were never told about is masked if it looks like one.
_TOKEN_SHAPES = (
    re.compile(r"\b[A-Za-z0-9_-]{23,28}\.[A-Za-z0-9_-]{6,7}\.[A-Za-z0-9_-]{27,}\b"),
    re.compile(r"\bmfa\.[A-Za-z0-9_-]{20,}\b"),
)
_WEBHOOK_URL = re.compile(
    r"(https?://(?:[a-z]+\.)?discord(?:app)?\.com/api/webhooks/\d+/)[A-Za-z0-9_-]+",
    re.IGNORECASE,
)


class Redactor:
    """Replaces known secret values (and anything token-shaped) with ``[redacted]``."""

    def __init__(self, secrets: Iterable[str] = ()) -> None:
        self._secrets: list[str] = []
        for secret in secrets:
            self.add(secret)

    def add(self, secret: str | None) -> None:
        if secret and len(secret) >= 6 and secret not in self._secrets:
            self._secrets.append(secret)
            self._secrets.sort(key=len, reverse=True)  # mask longer secrets first

    def __call__(self, text: str) -> str:
        for secret in self._secrets:
            text = text.replace(secret, MASK)
        for shape in _TOKEN_SHAPES:
            text = shape.sub(MASK, text)
        return _WEBHOOK_URL.sub(rf"\1{MASK}", text)
