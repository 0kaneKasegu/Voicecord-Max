"""The small, dependency-free helpers."""

from __future__ import annotations

import pytest

from voicecord_max.utils import Backoff, format_duration, parse_channel_ref, truncate

GUILD = "200000000000000001"
CHANNEL = "300000000000000001"
MESSAGE = "400000000000000001"


@pytest.mark.parametrize(
    "text",
    [
        CHANNEL,
        f"  {CHANNEL}\n",
        f"<#{CHANNEL}>",
        f"https://discord.com/channels/{GUILD}/{CHANNEL}",
        f"https://discord.com/channels/{GUILD}/{CHANNEL}/",
        f"https://ptb.discord.com/channels/{GUILD}/{CHANNEL}",
        f"https://canary.discord.com/channels/{GUILD}/{CHANNEL}",
        f"https://discordapp.com/channels/{GUILD}/{CHANNEL}",
        f"https://discord.com/channels/@me/{CHANNEL}",
        f"https://discord.com/channels/{GUILD}/{CHANNEL}/{MESSAGE}",  # a link to a message in it
        f"https://discord.com/channels/{GUILD}/{CHANNEL}?event=1",
        f"http://discord.com/channels/{GUILD}/{CHANNEL}",
    ],
)
def test_parse_channel_ref_finds_the_channel(text: str) -> None:
    assert parse_channel_ref(text) == CHANNEL


@pytest.mark.parametrize(
    "text",
    [
        "",
        "lounge",
        "12345",
        "<#abc>",
        f"<@{CHANNEL}>",  # a user mention is not a channel
        f"<#{CHANNEL}> and more",
        f"{CHANNEL} {CHANNEL}",
        f"https://evil.example/channels/{GUILD}/{CHANNEL}",
        f"https://discord.com.evil.example/channels/{GUILD}/{CHANNEL}",
        f"https://discord.com/users/{CHANNEL}",
    ],
)
def test_parse_channel_ref_rejects_everything_else(text: str) -> None:
    assert parse_channel_ref(text) is None


@pytest.mark.parametrize(
    ("text", "limit", "expected"),
    [
        ("hello", 10, "hello"),
        ("hello", 5, "hello"),
        ("hello world", 8, "hello w\u2026"),
        ("hello world", 6, "hello\u2026"),
        ("ab cd", 4, "ab\u2026"),  # no dangling space before the ellipsis
        ("abcdef", 1, "\u2026"),
        ("abcdef", 0, ""),
        ("", 3, ""),
    ],
)
def test_truncate(text: str, limit: int, expected: str) -> None:
    assert truncate(text, limit) == expected


@pytest.mark.parametrize("limit", range(12))
def test_truncate_never_exceeds_the_limit(limit: int) -> None:
    assert len(truncate("the quick brown fox", limit)) <= limit


@pytest.mark.parametrize(
    ("seconds", "expected"),
    [
        (0, "0s"),
        (-5, "0s"),
        (59.9, "59s"),
        (60, "1m"),
        (3599, "59m"),
        (3600, "1h"),
        (3661, "1h 1m"),
        (86400, "1d"),
        (93784, "1d 2h 3m"),
        (86400 * 30 + 59, "30d"),
    ],
)
def test_format_duration(seconds: float, expected: str) -> None:
    assert format_duration(seconds) == expected


def test_backoff_doubles_up_to_the_maximum_and_resets() -> None:
    backoff = Backoff(1.0, 10.0, jitter=0.0)
    assert [backoff.next() for _ in range(6)] == [1.0, 2.0, 4.0, 8.0, 10.0, 10.0]
    backoff.reset()
    assert backoff.next() == 1.0


def test_backoff_jitter_stays_within_its_bounds() -> None:
    for attempt in range(8):
        backoff = Backoff(1.0, 16.0, jitter=0.2)
        for _ in range(attempt):
            backoff.next()
        nominal = min(16.0, 2.0**attempt)
        for _ in range(30):
            copy = Backoff(1.0, 16.0, jitter=0.2)
            for _ in range(attempt):
                copy.next()
            assert 0.8 * nominal <= copy.next() <= 1.2 * nominal


def test_backoff_survives_a_huge_number_of_failures() -> None:
    backoff = Backoff(1.0, 60.0, jitter=0.0)
    for _ in range(10_000):
        delay = backoff.next()
    assert delay == 60.0
