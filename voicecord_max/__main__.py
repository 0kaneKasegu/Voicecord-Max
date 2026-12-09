"""Command line entry point: ``python -m voicecord_max``."""

from __future__ import annotations

import argparse
import asyncio
import logging
import sys
from collections.abc import Sequence
from pathlib import Path

from . import __version__
from .app import EXIT_CONFIG, EXIT_OK, Application
from .config import ConfigError, Settings, load_environment
from .logging_setup import configure_logging
from .redact import Redactor

log = logging.getLogger("voicecord_max")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="voicecord-max",
        description="Keep your own Discord account online in a voice or stage channel.",
        epilog="Settings are read from environment variables; see .env.example.",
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


async def _serve(app: Application) -> int:
    app.install_signal_handlers()
    return await app.run()


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    env, warnings = load_environment(args.env_file)
    try:
        settings = Settings.from_env(env)
    except ConfigError as exc:
        print(f"Configuration error: {exc}", file=sys.stderr)
        return EXIT_CONFIG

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
