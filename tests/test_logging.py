"""Secret scrubbing, the console formatter, and the handler that feeds the webhook."""

from __future__ import annotations

import logging
import re
import sys
from collections.abc import Iterator
from unittest.mock import MagicMock, patch

import pytest

from tests.samples import TOKEN
from voicecord_max.logging_setup import (
    RedactingFormatter,
    WebhookHandler,
    attach_webhook,
    configure_logging,
    detach_webhook,
    event,
)
from voicecord_max.redact import MASK, Redactor

USER_ID = "100000000000000001"


# -- Redactor ---------------------------------------------------------------------------------


def test_known_secrets_are_masked_wherever_they_appear() -> None:
    redact = Redactor(["supersecretvalue"])
    assert redact("a supersecretvalue b supersecretvalue") == f"a {MASK} b {MASK}"
    assert redact("nothing to hide") == "nothing to hide"


@pytest.mark.parametrize("secrets", [["abcdef", "abcdefghijkl"], ["abcdefghijkl", "abcdef"]])
def test_the_longer_secret_wins_when_one_contains_the_other(secrets: list[str]) -> None:
    assert Redactor(secrets)("x abcdefghijkl y") == f"x {MASK} y"


def test_empty_and_tiny_secrets_are_ignored_so_they_cannot_wreck_the_text() -> None:
    redact = Redactor(["", "short", "a"])
    redact.add(None)
    assert redact("a short and sweet text") == "a short and sweet text"


def test_secrets_can_be_added_later_and_twice() -> None:
    redact = Redactor()
    redact.add("late-secret-value")
    redact.add("late-secret-value")
    assert redact("the late-secret-value") == f"the {MASK}"


def test_a_token_shaped_string_is_masked_even_when_nobody_declared_it() -> None:
    assert Redactor()(f"token={TOKEN}!") == f"token={MASK}!"
    assert Redactor()("mfa." + "A" * 30) == MASK


@pytest.mark.parametrize(
    "host",
    ["discord.com", "discordapp.com", "ptb.discord.com", "canary.discord.com", "DISCORD.COM"],
)
def test_the_secret_part_of_a_webhook_url_is_masked_even_when_undeclared(host: str) -> None:
    masked = Redactor()(
        f"posting to https://{host}/api/webhooks/123456789012345678/abcDEF_-123 now"
    )
    assert masked == f"posting to https://{host}/api/webhooks/123456789012345678/{MASK} now"


@pytest.mark.parametrize(
    "text",
    [
        "Connected to **Lounge** in **Test Server**",
        "channel 300000000000000001",
        "version 1.2.3",
        "https://discord.com/channels/200000000000000001/300000000000000001",
        "discord.gg/invite and a.b.c",
        "",
    ],
)
def test_ordinary_text_is_left_alone(text: str) -> None:
    assert Redactor([TOKEN])(text) == text


# -- the console formatter ---------------------------------------------------------------------


def make_record(
    message: str = "hello",
    level: int = logging.INFO,
    exc_info: tuple | None = None,  # type: ignore[type-arg]
    name: str = "voicecord_max.test",
    args: tuple[object, ...] | None = None,
) -> logging.LogRecord:
    return logging.LogRecord(name, level, __file__, 1, message, args, exc_info)


def test_the_console_line_layout() -> None:
    out = RedactingFormatter(Redactor()).format(make_record("hello"))
    assert re.fullmatch(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ INFO    voicecord_max.test: hello", out)


def test_console_timestamps_are_utc() -> None:
    record = make_record()
    record.created = 0.0
    assert RedactingFormatter(Redactor()).format(record).startswith("1970-01-01T00:00:00Z ")


def test_secrets_are_masked_in_the_message_its_arguments_and_the_traceback() -> None:
    try:
        raise RuntimeError(f"boom {TOKEN}")
    except RuntimeError:
        info = sys.exc_info()
    record = make_record("failed for %s", logging.ERROR, info, args=(TOKEN,))
    out = RedactingFormatter(Redactor([TOKEN])).format(record)
    assert TOKEN not in out
    assert out.count(MASK) >= 2
    assert "Traceback" in out
    assert "RuntimeError" in out


@pytest.fixture
def clean_logging() -> Iterator[None]:
    root, package = logging.getLogger(), logging.getLogger("voicecord_max")
    handlers, root_level, package_level = list(root.handlers), root.level, package.level
    yield
    root.handlers[:] = handlers
    root.setLevel(root_level)
    package.setLevel(package_level)


@pytest.mark.usefixtures("clean_logging")
def test_configure_logging_sets_up_a_quiet_redacting_console(
    capsys: pytest.CaptureFixture[str],
) -> None:
    console = configure_logging(logging.WARNING, Redactor([TOKEN]))
    assert console in logging.getLogger().handlers
    assert console.level == logging.WARNING
    assert logging.getLogger().level == logging.WARNING  # libraries only speak up at WARNING
    assert logging.getLogger("voicecord_max").level == logging.WARNING

    logging.getLogger("voicecord_max.test").info("not shown")
    logging.getLogger("voicecord_max.test").warning("leaked %s", TOKEN)
    out = capsys.readouterr().out
    assert "not shown" not in out
    assert TOKEN not in out
    assert f"leaked {MASK}" in out


@pytest.mark.usefixtures("clean_logging")
def test_the_package_logger_is_as_chatty_as_the_most_verbose_handler() -> None:
    configure_logging(logging.WARNING, Redactor(), webhook_level=logging.INFO)
    assert logging.getLogger("voicecord_max").level == logging.INFO
    configure_logging(logging.DEBUG, Redactor(), webhook_level=logging.INFO)
    assert logging.getLogger("voicecord_max").level == logging.DEBUG
    configure_logging(logging.ERROR, Redactor())
    assert logging.getLogger("voicecord_max").level == logging.ERROR


# -- the handler that feeds the webhook ----------------------------------------------------------


def test_the_handler_forwards_title_style_and_exception_summary() -> None:
    sink = MagicMock()
    try:
        raise ValueError("bad value")
    except ValueError:
        info = sys.exc_info()
    record = make_record("something broke", logging.ERROR, info)
    record.__dict__.update(event("Title here", "error"))
    WebhookHandler(sink, logging.INFO).emit(record)
    sink.submit.assert_called_once_with(
        level=logging.ERROR,
        title="Title here",
        style="error",
        text="something broke\n`ValueError: bad value`",
        mention=None,
    )


def test_a_record_without_an_embed_title_is_forwarded_with_none() -> None:
    sink = MagicMock()
    WebhookHandler(sink, logging.INFO).emit(make_record("plain"))
    sink.submit.assert_called_once_with(
        level=logging.INFO, title=None, style=None, text="plain", mention=None
    )


def test_the_handler_forwards_who_to_ping() -> None:
    sink = MagicMock()
    record = make_record("dropped out", logging.WARNING)
    record.__dict__.update(event("Voice disconnected", "warn", mention=USER_ID))
    WebhookHandler(sink, logging.INFO).emit(record)
    sink.submit.assert_called_once_with(
        level=logging.WARNING,
        title="Voice disconnected",
        style="warn",
        text="dropped out",
        mention=USER_ID,
    )


@pytest.mark.parametrize("name", ["voicecord_max.webhook", "voicecord_max.webhook.deeper"])
def test_the_handler_never_reports_the_webhooks_own_trouble(name: str) -> None:
    sink = MagicMock()
    WebhookHandler(sink, logging.INFO).emit(make_record("webhook down", name=name))
    sink.submit.assert_not_called()


def test_a_broken_sink_cannot_break_logging() -> None:
    sink = MagicMock()
    sink.submit.side_effect = RuntimeError("sink broke")
    handler = WebhookHandler(sink, logging.INFO)
    with patch.object(handler, "handleError") as handle_error:
        handler.emit(make_record("anything"))
    handle_error.assert_called_once()


@pytest.mark.usefixtures("clean_logging")
def test_attaching_applies_the_level_and_detaching_stops_the_flow() -> None:
    sink = MagicMock()
    handler = attach_webhook(sink, logging.WARNING)
    log = logging.getLogger("voicecord_max.attach-test")
    log.info("too quiet")
    log.warning("loud enough")
    assert sink.submit.call_count == 1
    detach_webhook(handler)
    log.warning("after detaching")
    assert sink.submit.call_count == 1
