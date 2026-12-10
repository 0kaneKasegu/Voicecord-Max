"""First-run setup: asks for the three settings and saves them to a ``.env`` file."""

from __future__ import annotations

import contextlib
import getpass
import os
import tempfile
from collections.abc import Callable, Mapping
from pathlib import Path

from dotenv import dotenv_values

from .config import EDITABLE_SETTINGS, ConfigError, Settings

Ask = Callable[[str], str]
Say = Callable[[str], None]

_HEADER = """\
# Voicecord Max settings. Written by the setup; edit it by hand or run the setup again:
#   python run.py --setup
# Keep this file private: the token gives full access to your account.
"""

_NOTES = {
    "DISCORD_TOKEN": "# Required. Your account's token (README: How to get your Discord token).",
    "VOICE_CHANNEL_ID": "# Optional. The voice or stage channel to stay in; empty: use vc!join.",
    "WEBHOOK_URL": "# Optional. A Discord webhook that receives the logs; empty: no logs.",
}

_INTRO = """\
Voicecord Max setup
-------------------
Your answers are saved in {path}. Press Enter to keep the value shown in [brackets]."""

_TOKEN_HELP = """
1/3  Discord token (required). What you type is hidden.
     Not sure where to find it? See "How to get your Discord token" in the README."""

_CHANNEL_HELP = """
2/3  Voice channel (optional)
     In Discord, turn on Settings > Advanced > Developer Mode, then right-click the voice
     channel and choose Copy Channel ID. A channel link works too. Press Enter to skip it
     and join later with the vc!join command."""

_WEBHOOK_HELP = """
3/3  Webhook URL (optional). What you type is hidden.
     Receives the logs (joins, disconnects, AFK replies). In Discord: channel settings >
     Integrations > Webhooks > New Webhook > Copy Webhook URL. Press Enter to skip it."""

_CLEAR = "-"


def _read(name: str, raw: str | None) -> str | None:
    """The cleaned-up value of one setting, ``None`` if blank; raises ``ConfigError`` if invalid."""
    if raw is None or not raw.strip():
        return None
    # Reuse the real validation, so the wizard accepts exactly what the app accepts.
    settings = Settings.from_env({"DISCORD_TOKEN": "x", name: raw})
    if name == "DISCORD_TOKEN":
        return settings.token.reveal()
    if name == "VOICE_CHANNEL_ID":
        return settings.voice.channel_id
    return settings.webhook.url.reveal() if settings.webhook.url else None


def _ask_value(
    name: str,
    prompt: str,
    ask: Ask,
    say: Say,
    *,
    current: str | None,
    required: bool,
    shown: str,
) -> str | None:
    """Ask until the answer is valid. Enter keeps *current*; ``-`` clears an optional value."""
    suffix = f" [{shown}]" if current else ""
    while True:
        answer = ask(f"{prompt}{suffix}: ").strip()
        if not answer:
            if current:
                return current
            if not required:
                return None
            say("The token is required. Paste it and press Enter (Ctrl+C cancels).")
            continue
        if answer == _CLEAR and not required:
            return None
        try:
            value = _read(name, answer)
        except ConfigError as exc:
            say(f"That does not work: {exc}")
            continue
        if value is not None:
            return value


def _existing(name: str, saved: Mapping[str, str | None]) -> str | None:
    """The value already in the file, if it is still valid."""
    try:
        return _read(name, saved.get(name))
    except ConfigError:
        return None


def write_env_file(path: Path, values: Mapping[str, str | None]) -> None:
    """Write the three settings to *path*, readable by the owner only where that is possible."""
    lines = [_HEADER]
    for name in EDITABLE_SETTINGS:
        lines += [_NOTES[name], f"{name}={values.get(name) or ''}", ""]
    path.parent.mkdir(parents=True, exist_ok=True)
    # Write a private temp file next to the target and swap it in: no half-written .env.
    handle, temp = tempfile.mkstemp(dir=path.parent, prefix=".env-", suffix=".tmp")
    try:
        with os.fdopen(handle, "w", encoding="utf-8", newline="\n") as stream:
            stream.write("\n".join(lines))
        os.replace(temp, path)
    except BaseException:
        with contextlib.suppress(OSError):
            os.unlink(temp)
        raise


def run_setup(
    env_file: Path,
    *,
    ask: Ask = input,
    ask_secret: Ask = getpass.getpass,
    say: Say = print,
) -> bool:
    """Ask for the settings and save them. Returns ``False`` if the user cancelled."""
    saved: Mapping[str, str | None] = {}
    if env_file.is_file():
        saved = dotenv_values(env_file)  # the file only: never copy the real environment into it
    say(_INTRO.format(path=env_file))
    try:
        say(_TOKEN_HELP)
        token = _ask_value(
            "DISCORD_TOKEN",
            "Token",
            ask_secret,
            say,
            current=_existing("DISCORD_TOKEN", saved),
            required=True,
            shown="Enter keeps the saved token",
        )
        say(_CHANNEL_HELP)
        channel_now = _existing("VOICE_CHANNEL_ID", saved)
        channel = _ask_value(
            "VOICE_CHANNEL_ID",
            "Channel ID",
            ask,
            say,
            current=channel_now,
            required=False,
            shown=f"{channel_now}, - clears it",
        )
        say(_WEBHOOK_HELP)
        webhook = _ask_value(
            "WEBHOOK_URL",
            "Webhook URL",
            ask_secret,
            say,
            current=_existing("WEBHOOK_URL", saved),
            required=False,
            shown="Enter keeps the saved webhook, - clears it",
        )
    except (KeyboardInterrupt, EOFError):
        say("\nSetup cancelled. Nothing was saved.")
        return False

    try:
        write_env_file(
            env_file,
            {"DISCORD_TOKEN": token, "VOICE_CHANNEL_ID": channel, "WEBHOOK_URL": webhook},
        )
    except OSError as exc:
        say(f"Could not write {env_file}: {exc.strerror or exc}.")
        say("Set DISCORD_TOKEN (and the optional settings) as environment variables instead.")
        return False
    private = " Only your user account can read it." if os.name == "posix" else ""
    say(f"\nSaved to {env_file}.{private}")
    return True
