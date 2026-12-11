"""Command line entry point: ``python -m voicecord_max``."""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import logging
import sys
from collections.abc import Sequence
from pathlib import Path

from . import __version__
from .app import EXIT_CONFIG, EXIT_OK, Application
from .config import ConfigError, MissingTokenError, Settings, load_environment
from .logging_setup import configure_logging
from .redact import Redactor
from .wizard import run_setup

log = logging.getLogger("voicecord_max")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="voicecord-max",
        description="Keep your own Discord account online in a voice or stage channel.",
        epilog="Settings: DISCORD_TOKEN, VOICE_CHANNEL_ID and WEBHOOK_URL (see .env.example).",
    )
    parser.add_argument(
        "--setup",
        action="store_true",
        help="ask for the three settings and save them to the .env file, then exit",
    )
    parser.add_argument(
        "--env-file",
        type=Path,
        default=Path(".env"),
        help="file with KEY=value settings (default: .env; real environment variables win)",
    )
    parser.add_argument(
        "--check",
        action="store_true",
        help="verify the token, channel, webhook and server icon, then exit",
    )
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    return parser


def _make_console_safe() -> None:
    """Show a character the console cannot display as ``\\u1234`` instead of crashing."""
    for stream in (sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)
        if reconfigure is not None:
            with contextlib.suppress(ValueError, OSError):
                reconfigure(errors="backslashreplace")


def _interactive() -> bool:
    try:
        return sys.stdin.isatty() and sys.stdout.isatty()
    except (AttributeError, ValueError):  # closed or replaced streams
        return False


def _load_settings(env_file: Path) -> tuple[Settings, list[str]] | None:
    """Read the settings; on a first run at a terminal, ask for them. ``None``: cannot go on."""
    try:
        env, warnings = load_environment(env_file)
        try:
            return Settings.from_env(env), warnings
        except MissingTokenError:
            if not _interactive():
                raise
        print("No Discord token is set yet, so let's set it up first.\n")
        if not run_setup(env_file):
            return None
        print("\nStarting Voicecord Max...\n")
        env, warnings = load_environment(env_file)
        return Settings.from_env(env), warnings
    except ConfigError as exc:
        print(f"Configuration error: {exc}", file=sys.stderr)
        return None


async def _serve(app: Application) -> int:
    app.install_signal_handlers()
    while True:
        code = await app.run()
        # ``vc!restart`` ends the run cleanly; the same settings are used for the next one.
        if not await app.wait_for_restart():
            return code


def main(argv: Sequence[str] | None = None) -> int:
    _make_console_safe()
    args = build_parser().parse_args(argv)
    if args.setup:
        if not run_setup(args.env_file):
            return EXIT_CONFIG
        print("Start Voicecord Max by running the same command without --setup.")
        return EXIT_OK

    loaded = _load_settings(args.env_file)
    if loaded is None:
        return EXIT_CONFIG
    settings, warnings = loaded

    redactor = Redactor(settings.secret_values())
    webhook_level = settings.webhook.level if settings.webhook.url else None
    configure_logging(settings.log_level, redactor, webhook_level=webhook_level)
    for warning in warnings:
        log.warning(warning)

    app = Application(settings, redactor)
    try:
        if args.check:
            return asyncio.run(app.check())
        return asyncio.run(_serve(app))
    except KeyboardInterrupt:  # Windows has no loop signal handlers
        return EXIT_OK


if __name__ == "__main__":
    sys.exit(main())
