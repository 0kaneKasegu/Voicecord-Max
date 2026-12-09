"""A tiny JSON file that remembers runtime changes across restarts."""

from __future__ import annotations

import json
import logging
import os
from dataclasses import dataclass
from pathlib import Path

log = logging.getLogger(__name__)


@dataclass(frozen=True, slots=True)
class PersistedState:
    channel_id: str | None
    self_mute: bool
    self_deaf: bool
    status: str


class StateStore:
    """Saves the channel / mute / deaf / status the user last chose with a command.

    The file is tied to the configured starting point (see ``Settings.fingerprint``): if you
    edit your configuration, the saved state is ignored so the new configuration wins.
    """

    def __init__(self, path: Path | None, fingerprint: str) -> None:
        self._path = path
        self._fingerprint = fingerprint
        self._warned = False

    def load(self) -> PersistedState | None:
        if self._path is None or not self._path.is_file():
            return None
        try:
            raw = json.loads(self._path.read_text(encoding="utf-8"))
            if raw.get("fingerprint") != self._fingerprint:
                log.info("Configuration changed since the last run; ignoring the saved state")
                return None
            channel = raw.get("channel_id")
            return PersistedState(
                channel_id=str(channel) if channel else None,
                self_mute=bool(raw["self_mute"]),
                self_deaf=bool(raw["self_deaf"]),
                status=str(raw["status"]),
            )
        except (OSError, ValueError, KeyError, TypeError, AttributeError) as exc:
            log.warning("Ignoring unreadable state file %s: %s", self._path, exc)
            return None

    def save(self, state: PersistedState) -> None:
        if self._path is None:
            return
        payload = {
            "fingerprint": self._fingerprint,
            "channel_id": state.channel_id,
            "self_mute": state.self_mute,
            "self_deaf": state.self_deaf,
            "status": state.status,
        }
        try:
            self._path.parent.mkdir(parents=True, exist_ok=True)
            temporary = self._path.with_name(self._path.name + ".tmp")
            descriptor = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
            with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
                json.dump(payload, handle)
            os.replace(temporary, self._path)
        except OSError as exc:
            if not self._warned:  # warn once; a read-only disk should not spam the logs
                log.warning(
                    "Cannot save state to %s (%s); changes will not survive a restart",
                    self._path,
                    exc,
                )
                self._warned = True
