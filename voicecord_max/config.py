"""Configuration, read from environment variables (optionally via a ``.env`` file)."""

from __future__ import annotations

import hashlib
import logging
import os
import re
import stat
from collections.abc import Mapping
from dataclasses import dataclass, field
from enum import IntEnum, StrEnum
from pathlib import Path
from typing import Literal
from urllib.parse import urlsplit

from dotenv import dotenv_values

from .utils import parse_channel_ref, validate_template

TEMPLATE_FIELDS = ("channel", "guild", "status", "kind")

_WEBHOOK_URL = re.compile(
    r"^https://(?:(?:ptb|canary)\.)?discord(?:app)?\.com/api/webhooks/\d+/[\w-]+/?$"
)
_TRUE = frozenset({"1", "true", "yes", "on", "y"})
_FALSE = frozenset({"0", "false", "no", "off", "n"})
_DISABLED = frozenset({"off", "none", "false", "0", "no"})

DEFAULT_BUTTON_LABEL = "Voicecord Max GitHub"
DEFAULT_BUTTON_URL = "https://google.com"
BUTTON_LABEL_LIMIT = 32  # Discord's limits for the button of a rich presence
BUTTON_URL_LIMIT = 512


class ConfigError(ValueError):
    """The configuration is missing something or contains an invalid value."""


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


class Status(StrEnum):
    ONLINE = "online"
    IDLE = "idle"
    DND = "dnd"


_STATUS_ALIASES = {
    "online": Status.ONLINE,
    "active": Status.ONLINE,
    "idle": Status.IDLE,
    "away": Status.IDLE,
    "dnd": Status.DND,
    "donotdisturb": Status.DND,
    "do-not-disturb": Status.DND,
    "do_not_disturb": Status.DND,
    "busy": Status.DND,
}


def parse_status(raw: str) -> Status:
    """Map ``online`` / ``idle`` / ``dnd`` (and a few friendly aliases) to a ``Status``."""
    try:
        return _STATUS_ALIASES[raw.strip().lower().replace(" ", "")]
    except KeyError:
        raise ValueError(f"unknown status {raw!r}; use online, idle or dnd") from None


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
class PresenceSettings:
    status: Status = Status.ONLINE
    #: Tells Discord whether the session counts as "away from keyboard".
    afk: bool = False


@dataclass(frozen=True, slots=True)
class RpcSettings:
    enabled: bool = True
    application_id: str | None = None
    activity_type: ActivityType = ActivityType.PLAYING
    name: str = "{channel}"
    details: str = "{status}"
    state: str = "{guild}"
    #: The clickable button under the activity. It is only sent together with an application ID;
    #: ``button_url=None`` removes it.
    button_label: str = DEFAULT_BUTTON_LABEL
    button_url: str | None = DEFAULT_BUTTON_URL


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


@dataclass(frozen=True, slots=True)
class Tuning:
    """Timing knobs. The defaults suit production; the tests shrink them."""

    watchdog_interval: float = 20.0  # how often the voice supervisor double-checks
    rejoin_delay: float = 3.0  # settle time before reacting to an unexpected disconnect
    confirm_timeout: float = 10.0  # how long to wait for Discord to confirm a join
    retry_backoff_base: float = 5.0
    retry_backoff_max: float = 300.0
    flap_limit: int = 5  # this many forced disconnects ...
    flap_window: float = 600.0  # ... within this many seconds ...
    flap_cooldown: float = 900.0  # ... pause auto-rejoin for this long
    call_timer_grace: float = 120.0  # a short gap does not reset the call timer
    metadata_refresh_interval: float = 300.0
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
    presence: PresenceSettings = field(default_factory=PresenceSettings)
    rpc: RpcSettings = field(default_factory=RpcSettings)
    commands: CommandSettings = field(default_factory=CommandSettings)
    webhook: WebhookSettings = field(default_factory=WebhookSettings)
    log_level: int = logging.INFO
    state_file: Path | None = None
    api_base: str = "https://discord.com/api/v9"
    gateway_url: str = "wss://gateway.discord.gg"
    tuning: Tuning = field(default_factory=Tuning)

    @classmethod
    def from_env(cls, env: Mapping[str, str]) -> Settings:
        get = _Env(env)

        token = get.text("DISCORD_TOKEN")
        if token is None:
            raise ConfigError("DISCORD_TOKEN is not set. Copy .env.example to .env and fill it in.")
        if re.search(r"\s", token):
            raise ConfigError("DISCORD_TOKEN must not contain spaces or line breaks.")

        channel_id = None
        if (channel_raw := get.text("VOICE_CHANNEL_ID")) is not None:
            channel_id = parse_channel_ref(channel_raw)
            if channel_id is None:
                raise ConfigError(
                    "VOICE_CHANNEL_ID must be a channel ID, a <#mention> or a channel link."
                )

        try:
            status = parse_status(get.text("STATUS") or "online")
        except ValueError as exc:
            raise ConfigError(f"STATUS: {exc}") from exc

        webhook_url = get.text("WEBHOOK_URL")
        if webhook_url is not None and not _WEBHOOK_URL.match(webhook_url):
            raise ConfigError("WEBHOOK_URL is not a valid Discord webhook URL.")

        application_id = get.text("RPC_APPLICATION_ID")
        if application_id is not None and not application_id.isdigit():
            raise ConfigError("RPC_APPLICATION_ID must be the numeric Application ID.")
        try:
            activity_type = ActivityType[(get.text("RPC_ACTIVITY_TYPE") or "playing").upper()]
        except KeyError:
            raise ConfigError(
                "RPC_ACTIVITY_TYPE must be playing, listening, watching or competing."
            ) from None
        rpc_defaults = RpcSettings()
        templates = {
            name: get.text(f"RPC_{name.upper()}") or getattr(rpc_defaults, name)
            for name in ("name", "details", "state")
        }
        for name, template in templates.items():
            try:
                validate_template(template, TEMPLATE_FIELDS, label=f"RPC_{name.upper()}")
            except ValueError as exc:
                raise ConfigError(str(exc)) from exc

        button_label = get.text("RPC_BUTTON_LABEL") or DEFAULT_BUTTON_LABEL
        if len(button_label) > BUTTON_LABEL_LIMIT:
            raise ConfigError(
                f"RPC_BUTTON_LABEL is {len(button_label)} characters long; "
                f"Discord allows at most {BUTTON_LABEL_LIMIT}."
            )
        button_raw = get.text("RPC_BUTTON_URL")
        if button_raw is None:
            button_url: str | None = DEFAULT_BUTTON_URL
        elif button_raw.lower() in _DISABLED:
            button_url = None
        else:
            button_url = _parse_button_url(button_raw)

        channel_ids = []
        for item in re.split(r"[,\s]+", get.text("COMMAND_CHANNEL_IDS") or ""):
            if not item:
                continue
            parsed = parse_channel_ref(item)
            if parsed is None:
                raise ConfigError(f"COMMAND_CHANNEL_IDS: {item!r} is not a channel ID.")
            channel_ids.append(parsed)

        prefix = get.text("COMMAND_PREFIX") or CommandSettings().prefix

        state_raw = get.text("STATE_FILE")
        if state_raw is None:
            state_file: Path | None = Path("data/state.json")
        elif state_raw.lower() in _DISABLED:
            state_file = None
        else:
            state_file = Path(state_raw).expanduser()

        moved = get.choice("ON_MOVED", "return", ("return", "follow"))
        on_moved: Literal["return", "follow"] = "follow" if moved == "follow" else "return"

        return cls(
            token=Secret(token),
            voice=VoiceSettings(
                channel_id=channel_id,
                self_mute=get.boolean("SELF_MUTE", False),
                self_deaf=get.boolean("SELF_DEAF", False),
                on_moved=on_moved,
                yield_to_other_sessions=get.boolean("YIELD_TO_OTHER_SESSIONS", True),
            ),
            presence=PresenceSettings(status=status, afk=get.boolean("PRESENCE_AFK", False)),
            rpc=RpcSettings(
                enabled=get.boolean("RPC_ENABLED", True),
                application_id=application_id,
                activity_type=activity_type,
                name=templates["name"],
                details=templates["details"],
                state=templates["state"],
                button_label=button_label,
                button_url=button_url,
            ),
            commands=CommandSettings(
                enabled=get.boolean("COMMANDS_ENABLED", True),
                prefix=prefix,
                channel_ids=frozenset(channel_ids),
                delete_after=get.number("COMMAND_DELETE_AFTER", 5.0),
            ),
            webhook=WebhookSettings(
                url=Secret(webhook_url) if webhook_url else None,
                level=get.level("WEBHOOK_LEVEL", logging.INFO),
                username=get.text("WEBHOOK_USERNAME") or WebhookSettings().username,
            ),
            log_level=get.level("LOG_LEVEL", logging.INFO),
            state_file=state_file,
        )

    def fingerprint(self) -> str:
        """Identifies the configured starting point; saved state is dropped if it changes."""
        basis = "|".join(
            str(part)
            for part in (
                self.voice.channel_id,
                self.presence.status.value,
                self.voice.self_mute,
                self.voice.self_deaf,
            )
        )
        return hashlib.sha256(basis.encode()).hexdigest()[:16]

    def secret_values(self) -> list[str]:
        """Every value that must never appear in logs."""
        values = [self.token.reveal()]
        if self.webhook.url:
            url = self.webhook.url.reveal()
            values += [url, url.rstrip("/").rsplit("/", 1)[-1]]
        return values

    def describe(self) -> dict[str, str]:
        """A summary that is safe to print or log (no secrets)."""
        return {
            "status": self.presence.status.value,
            "voice channel": self.voice.channel_id or "(none - waiting for a join command)",
            "self mute / deaf": f"{self.voice.self_mute} / {self.voice.self_deaf}",
            "rich presence": "on" if self.rpc.enabled else "off",
            "rpc application": self.rpc.application_id or "(not set - no server icon)",
            "rpc button": _describe_button(self.rpc),
            "commands": f"{self.commands.prefix}help" if self.commands.enabled else "off",
            "webhook logs": "on" if self.webhook.url else "off",
            "state file": str(self.state_file) if self.state_file else "off",
        }


def _parse_button_url(raw: str) -> str:
    """The link behind the button: an http(s) address Discord can open, without spaces."""
    try:
        parts = urlsplit(raw)
        usable = parts.scheme in ("http", "https") and bool(parts.hostname)
    except ValueError:  # an unbalanced bracket in the host, for example
        usable = False
    if not usable or re.search(r"\s", raw):
        raise ConfigError(
            "RPC_BUTTON_URL must be an http:// or https:// link without spaces (or off)."
        )
    if len(raw) > BUTTON_URL_LIMIT:
        raise ConfigError(
            f"RPC_BUTTON_URL is {len(raw)} characters long; Discord allows at most "
            f"{BUTTON_URL_LIMIT}."
        )
    return raw


def _describe_button(rpc: RpcSettings) -> str:
    if rpc.button_url is None:
        return "off"
    if rpc.application_id is None:
        return f"'{rpc.button_label}' (not shown - RPC_APPLICATION_ID is not set)"
    return f"'{rpc.button_label}' opens {rpc.button_url}"


class _Env:
    """Typed accessors over a mapping of environment variables."""

    def __init__(self, env: Mapping[str, str]) -> None:
        self._env = env

    def text(self, name: str) -> str | None:
        raw = self._env.get(name)
        if raw is None:
            return None
        value = raw.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
            value = value[1:-1].strip()
        return value or None

    def boolean(self, name: str, default: bool) -> bool:
        raw = self.text(name)
        if raw is None:
            return default
        lowered = raw.lower()
        if lowered in _TRUE:
            return True
        if lowered in _FALSE:
            return False
        raise ConfigError(f"{name} must be true or false (got {raw!r}).")

    def number(self, name: str, default: float, *, minimum: float = 0.0) -> float:
        raw = self.text(name)
        if raw is None:
            return default
        try:
            value = float(raw)
        except ValueError:
            raise ConfigError(f"{name} must be a number (got {raw!r}).") from None
        if value < minimum:
            raise ConfigError(f"{name} must be at least {minimum:g}.")
        return value

    def choice(self, name: str, default: str, choices: tuple[str, ...]) -> str:
        raw = self.text(name)
        if raw is None:
            return default
        if raw.lower() not in choices:
            raise ConfigError(f"{name} must be one of: {', '.join(choices)}.")
        return raw.lower()

    def level(self, name: str, default: int) -> int:
        raw = self.text(name)
        if raw is None:
            return default
        value = logging.getLevelNamesMapping().get(raw.upper())
        if value is None or value == logging.NOTSET:
            raise ConfigError(f"{name} must be DEBUG, INFO, WARNING, ERROR or CRITICAL.")
        return value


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
