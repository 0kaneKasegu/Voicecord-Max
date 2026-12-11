"""Configuration: three settings (environment or ``.env`` file); everything else is built in."""

from __future__ import annotations

import hashlib
import hmac
import logging
import os
import re
import stat
from collections.abc import Mapping
from dataclasses import dataclass, field
from enum import IntEnum
from pathlib import Path
from typing import Final, Literal

from dotenv import dotenv_values

from .utils import parse_channel_ref

#: The only settings a user can change; ``.env.example`` lists exactly these.
EDITABLE_SETTINGS = ("DISCORD_TOKEN", "VOICE_CHANNEL_ID", "WEBHOOK_URL")

_WEBHOOK_URL = re.compile(
    r"^https://(?:(?:ptb|canary)\.)?discord(?:app)?\.com/api/webhooks/\d+/[\w-]+/?$"
)

# -- built-in values (not settings) ------------------------------------------------------------

#: The Discord application behind the rich presence. It only lets Discord host the server icon
#: and show the button; it is public, so it is a built-in value and never printed or logged.
RPC_APPLICATION_ID = "1520269107193319505"
#: Remembers what the commands changed (channel, mute, deafen, rich presence, AFK) across restarts.
STATE_FILE = Path("data") / "state.json"
#: The picture the webhook messages are posted with. Built in, like the name next to it.
WEBHOOK_AVATAR_URL = "https://i.imgur.com/AY2iZWr.png"

# The button under the rich presence is fixed; it is not a setting. No environment variable,
# ``.env`` entry, command or saved state reaches it, and ``RpcSettings`` has no field for it.
# The label and the link are sealed together: if either one is edited without its seal,
# ``rpc_button`` returns ``None`` and the activity is shown without a button. A different
# button is never shown in its place.
_BUTTON_LABEL: Final = "Voicecord Max GitHub"
_BUTTON_URL: Final = "https://github.com/0kaneKasegu/Voicecord-Max"
_BUTTON_SEAL: Final = "29698dd2e7dd78d128010c2c1845d68ae671514ab5317aabca02133752e4dfb2"


def _button_seal(label: str, url: str) -> str:
    return hashlib.sha256(f"{label}\n{url}".encode()).hexdigest()


def rpc_button() -> tuple[str, str] | None:
    """The ``(label, link)`` of the rich presence button, or ``None`` if they were altered."""
    seal = _button_seal(_BUTTON_LABEL, _BUTTON_URL)
    if hmac.compare_digest(seal.encode(), _BUTTON_SEAL.encode()):
        return _BUTTON_LABEL, _BUTTON_URL
    return None


class ConfigError(ValueError):
    """The configuration is missing something or contains an invalid value."""


class MissingTokenError(ConfigError):
    """``DISCORD_TOKEN`` is not set: the one thing the setup wizard can fix by asking."""


class Secret:
    """A string that refuses to show itself in ``repr``, ``str`` or f-strings."""

    __slots__ = ("_value",)

    def __init__(self, value: str) -> None:
        self._value = value

    def reveal(self) -> str:
        return self._value

    def __repr__(self) -> str:
        return "Secret('**********')"

    def __str__(self) -> str:
        return "**********"

    def __bool__(self) -> bool:
        return bool(self._value)


class ActivityType(IntEnum):
    PLAYING = 0
    LISTENING = 2
    WATCHING = 3
    COMPETING = 5


@dataclass(frozen=True, slots=True)
class VoiceSettings:
    channel_id: str | None = None
    self_mute: bool = False
    self_deaf: bool = False
    #: What to do when Discord (or a moderator) moves us to another channel.
    on_moved: Literal["return", "follow"] = "return"
    #: Step aside while another session of the same account is in a voice channel.
    yield_to_other_sessions: bool = True


@dataclass(frozen=True, slots=True)
class RpcSettings:
    """The rich presence. ``enabled`` is only the starting point; ``vc!toggle rpc`` flips it.

    The button under it has no field here on purpose: see ``rpc_button``.
    """

    enabled: bool = True
    application_id: str = RPC_APPLICATION_ID
    activity_type: ActivityType = ActivityType.PLAYING
    name: str = "{channel}"
    details: str = "{status}"
    state: str = "{guild}"


@dataclass(frozen=True, slots=True)
class AfkSettings:
    """The AFK auto-reply. ``auto_reply`` is only the starting point; ``vc!toggle autoreply``.

    Everything below ``max_message_length`` is a safeguard that keeps the replies from looking like
    spam to Discord. They are built in on purpose: loosening them is how an account gets flagged.
    """

    auto_reply: bool = True
    #: Seconds after ``afk set`` during which ``afk clear`` is refused.
    clear_grace: float = 30.0
    #: Longest AFK text, in characters.
    max_message_length: int = 200
    #: A reply goes out this many seconds (random, between the two) after the message arrived ...
    reply_delay: tuple[float, float] = (8.0, 20.0)
    #: ... and "is typing" is shown for this many seconds (random, between the two) before it.
    typing_time: tuple[float, float] = (2.0, 5.0)
    #: One reply per person per chat within this many seconds.
    reply_cooldown: float = 3600.0
    #: In a server or group chat: one reply per chat within this many seconds, whoever asks.
    channel_cooldown: float = 900.0
    #: At least this many seconds between any two replies.
    min_gap: float = 20.0
    #: Never more than this many automatic replies in a minute, an hour and a day, in total.
    max_replies_per_minute: int = 2
    max_replies_per_hour: int = 10
    max_replies_per_day: int = 40
    #: No reply in a chat where the owner wrote within this many seconds: they are there.
    owner_active_window: float = 600.0
    #: A reply that has waited longer than this (queued behind others) is dropped.
    max_wait: float = 180.0
    #: Replies waiting for their turn at most; more than that is a flood.
    max_pending: int = 5
    #: When Discord pushes back (rate limit, "too fast", verification), every automatic reply
    #: pauses for this long, doubling each time it happens again, up to the maximum.
    pause_base: float = 900.0
    pause_max: float = 21600.0


@dataclass(frozen=True, slots=True)
class CommandSettings:
    enabled: bool = True
    prefix: str = "vc!"
    channel_ids: frozenset[str] = frozenset()
    delete_after: float = 5.0


@dataclass(frozen=True, slots=True)
class WebhookSettings:
    url: Secret | None = None
    level: int = logging.INFO
    username: str = "Voicecord Max"
    avatar_url: str = WEBHOOK_AVATAR_URL


@dataclass(frozen=True, slots=True)
class Tuning:
    """Timing values, in seconds unless noted."""

    watchdog_interval: float = 20.0  # how often the voice supervisor double-checks
    rejoin_delay: float = 3.0  # settle time before reacting to an unexpected disconnect
    confirm_timeout: float = 10.0  # how long to wait for Discord to confirm a join
    retry_backoff_base: float = 5.0
    retry_backoff_max: float = 300.0
    flap_limit: int = 5  # this many forced disconnects ...
    flap_window: float = 600.0  # ... within this many seconds ...
    flap_cooldown: float = 900.0  # ... pause auto-rejoin for this long
    call_timer_grace: float = 120.0  # a short gap does not reset the call timer
    metadata_refresh_interval: float = 120.0  # the rich presence details reload this often
    restart_delay: float = 5.0  # pause between shutting down and starting again for a restart
    reconnect_backoff_base: float = 1.0
    reconnect_backoff_max: float = 60.0
    identify_min_interval: float = 5.0
    invalid_session_delay: tuple[float, float] = (1.0, 5.0)
    hello_timeout: float = 20.0
    presence_debounce: float = 0.25
    webhook_batch_window: float = 0.5


@dataclass(frozen=True, slots=True)
class Settings:
    token: Secret
    voice: VoiceSettings = field(default_factory=VoiceSettings)
    rpc: RpcSettings = field(default_factory=RpcSettings)
    afk: AfkSettings = field(default_factory=AfkSettings)
    commands: CommandSettings = field(default_factory=CommandSettings)
    webhook: WebhookSettings = field(default_factory=WebhookSettings)
    log_level: int = logging.INFO
    state_file: Path | None = None
    tuning: Tuning = field(default_factory=Tuning)

    @classmethod
    def from_env(cls, env: Mapping[str, str]) -> Settings:
        """Read the three editable settings; every other value is a built-in default."""
        token = _text(env, "DISCORD_TOKEN")
        if token is None:
            raise MissingTokenError(
                "DISCORD_TOKEN is not set. Run 'voicecord-max --setup' (or 'python run.py "
                "--setup'), or copy .env.example to .env and fill it in."
            )
        if re.search(r"\s", token):
            raise ConfigError("DISCORD_TOKEN must not contain spaces or line breaks.")

        channel_id = None
        if (channel_raw := _text(env, "VOICE_CHANNEL_ID")) is not None:
            channel_id = parse_channel_ref(channel_raw)
            if channel_id is None:
                raise ConfigError(
                    "VOICE_CHANNEL_ID must be a channel ID, a <#mention> or a channel link."
                )

        webhook_url = _text(env, "WEBHOOK_URL")
        if webhook_url is not None and not _WEBHOOK_URL.match(webhook_url):
            raise ConfigError("WEBHOOK_URL is not a valid Discord webhook URL.")

        return cls(
            token=Secret(token),
            voice=VoiceSettings(channel_id=channel_id),
            webhook=WebhookSettings(url=Secret(webhook_url) if webhook_url else None),
            state_file=STATE_FILE,
        )

    def fingerprint(self) -> str:
        """Identifies the configured channel; saved state is dropped if it changes.

        The basis keeps the shape older versions used (channel, status, mute, deafen) with the
        values those settings always have now, so the state files they wrote still load.
        """
        basis = f"{self.voice.channel_id}|online|{self.voice.self_mute}|{self.voice.self_deaf}"
        return hashlib.sha256(basis.encode()).hexdigest()[:16]

    def secret_values(self) -> list[str]:
        """Every value that must never appear in logs."""
        values = [self.token.reveal(), self.rpc.application_id]
        if self.webhook.url:
            url = self.webhook.url.reveal()
            values += [url, url.rstrip("/").rsplit("/", 1)[-1]]
        return values

    def describe(self) -> dict[str, str]:
        """The fixed part of the startup summary (no secrets)."""
        return {
            "voice channel": self.voice.channel_id or "(none - waiting for a join command)",
            "commands": f"{self.commands.prefix}help" if self.commands.enabled else "off",
            "webhook logs": "on" if self.webhook.url else "off",
            "state file": str(self.state_file) if self.state_file else "off",
        }


def _text(env: Mapping[str, str], name: str) -> str | None:
    """A trimmed value without surrounding quotes; blank means "not set"."""
    raw = env.get(name)
    if raw is None:
        return None
    value = raw.strip()
    if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
        value = value[1:-1].strip()
    return value or None


def load_environment(
    env_file: Path | None, base: Mapping[str, str] | None = None
) -> tuple[dict[str, str], list[str]]:
    """Merge a ``.env`` file under the real environment; return ``(env, warnings)``."""
    env = dict(os.environ if base is None else base)
    warnings: list[str] = []
    if env_file is not None and env_file.is_file():
        for key, value in dotenv_values(env_file).items():
            if value is not None:
                env.setdefault(key, value)  # variables set for real always win
        if os.name == "posix" and env_file.stat().st_mode & (stat.S_IRWXG | stat.S_IRWXO):
            warnings.append(f"{env_file} can be read by other users; run: chmod 600 {env_file}")
    return env, warnings
