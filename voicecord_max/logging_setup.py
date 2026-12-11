"""Logging with secret redaction and an optional mirror to a Discord webhook."""

from __future__ import annotations

import logging
import sys
import time
from collections.abc import Sequence
from typing import TYPE_CHECKING, Any

from .redact import Redactor

if TYPE_CHECKING:
    from .webhook import WebhookSink

PACKAGE_LOGGER = "voicecord_max"
WEBHOOK_LOGGER = "voicecord_max.webhook"


#: One labelled block under the text of a webhook embed: ``(name, value)``.
EmbedField = tuple[str, str]


def event(
    title: str,
    style: str | None = None,
    *,
    mention: str | None = None,
    fields: Sequence[EmbedField] = (),
    inline: bool = True,
) -> dict[str, Any]:
    """``extra=`` for a log call that should show up as a titled, coloured webhook embed.

    *style* is one of ``success``, ``info``, ``warn``, ``error``; by default it follows the level.
    *mention* is the ID of a user the webhook message should ping (the owner's own alerts).
    *fields* are labelled blocks under the text, side by side when *inline* (counters) and one
    under the other otherwise (a list). The console never shows them.
    """
    return {
        "embed_title": title,
        "embed_style": style,
        "embed_mention": mention,
        "embed_fields": tuple(fields),
        "embed_inline": inline,
    }


class RedactingFormatter(logging.Formatter):
    """Console formatter that masks secrets, including those inside tracebacks."""

    converter = staticmethod(time.gmtime)

    def __init__(self, redactor: Redactor) -> None:
        super().__init__("%(asctime)sZ %(levelname)-7s %(name)s: %(message)s", "%Y-%m-%dT%H:%M:%S")
        self._redactor = redactor

    def format(self, record: logging.LogRecord) -> str:
        return self._redactor(super().format(record))


class WebhookHandler(logging.Handler):
    """Forwards log records of this package to a ``WebhookSink``."""

    def __init__(self, sink: WebhookSink, level: int) -> None:
        super().__init__(level)
        self._sink = sink

    def emit(self, record: logging.LogRecord) -> None:
        if record.name.startswith(WEBHOOK_LOGGER):
            return  # never report webhook failures through the webhook itself
        try:
            text = record.getMessage()
            if record.exc_info and record.exc_info[1] is not None:
                exc = record.exc_info[1]
                text += f"\n`{type(exc).__name__}: {exc}`"
            self._sink.submit(
                level=record.levelno,
                title=getattr(record, "embed_title", None),
                style=getattr(record, "embed_style", None),
                text=text,
                mention=getattr(record, "embed_mention", None),
                fields=getattr(record, "embed_fields", ()),
                inline_fields=getattr(record, "embed_inline", True),
            )
        except Exception:
            self.handleError(record)


def configure_logging(
    level: int, redactor: Redactor, *, webhook_level: int | None = None
) -> logging.Handler:
    """Console logging for the whole process; third-party libraries only speak up at WARNING.

    The package logger lets through whatever the more verbose of the console and the webhook
    wants; each handler then applies its own threshold.
    """
    console = logging.StreamHandler(sys.stdout)
    console.setLevel(level)
    console.setFormatter(RedactingFormatter(redactor))
    root = logging.getLogger()
    root.setLevel(logging.WARNING)
    root.addHandler(console)
    logging.getLogger(PACKAGE_LOGGER).setLevel(
        level if webhook_level is None else min(level, webhook_level)
    )
    return console


def attach_webhook(sink: WebhookSink, level: int) -> WebhookHandler:
    handler = WebhookHandler(sink, level)
    logging.getLogger(PACKAGE_LOGGER).addHandler(handler)
    return handler


def detach_webhook(handler: WebhookHandler) -> None:
    logging.getLogger(PACKAGE_LOGGER).removeHandler(handler)
