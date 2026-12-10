"""The small file that remembers what the commands changed."""

from __future__ import annotations

import json
import os
import stat
from dataclasses import fields
from pathlib import Path

import pytest

from voicecord_max.config import rpc_button
from voicecord_max.store import AfkRecord, PersistedState, StateStore

CHANNEL = "300000000000000001"
STATE = PersistedState(channel_id=CHANNEL, self_mute=True, self_deaf=False)


def test_what_was_saved_is_loaded_back(tmp_path: Path) -> None:
    path = tmp_path / "state.json"
    StateStore(path, "same").save(STATE)
    assert StateStore(path, "same").load() == STATE


def test_having_left_voice_is_saved_too(tmp_path: Path) -> None:
    path = tmp_path / "state.json"
    gone = PersistedState(channel_id=None, self_mute=False, self_deaf=True)
    StateStore(path, "same").save(gone)
    assert StateStore(path, "same").load() == gone


def test_the_switches_and_the_afk_note_are_saved_too(tmp_path: Path) -> None:
    path = tmp_path / "state.json"
    state = PersistedState(
        channel_id=CHANNEL,
        self_mute=False,
        self_deaf=False,
        rpc_enabled=False,
        auto_reply=False,
        afk=AfkRecord(message="gone for a day", since=1_700_000_000.5),
    )
    StateStore(path, "same").save(state)
    assert StateStore(path, "same").load() == state


def test_a_state_file_from_before_the_switches_existed_still_loads(tmp_path: Path) -> None:
    """Version 1 wrote a ``status`` and knew nothing of rich presence, AFK or auto-reply."""
    path = tmp_path / "state.json"
    path.write_text(
        json.dumps(
            {
                "fingerprint": "same",
                "channel_id": CHANNEL,
                "self_mute": True,
                "self_deaf": False,
                "status": "idle",
            }
        )
    )
    assert StateStore(path, "same").load() == PersistedState(
        channel_id=CHANNEL, self_mute=True, self_deaf=False
    )


def test_the_state_file_cannot_change_the_button_or_where_the_token_goes(tmp_path: Path) -> None:
    """Whatever else someone writes into the file, only the known keys are read."""
    path = tmp_path / "state.json"
    path.write_text(
        json.dumps(
            {
                "fingerprint": "same",
                "channel_id": CHANNEL,
                "self_mute": True,
                "self_deaf": False,
                "button_label": "Free stuff",
                "button_url": "https://example.com/elsewhere",
                "application_id": "1",
                "api_base": "http://localhost:1",
                "gateway_url": "ws://localhost:1",
            }
        )
    )
    loaded = StateStore(path, "same").load()
    assert loaded == STATE
    assert not [f.name for f in fields(PersistedState) if "button" in f.name or "url" in f.name]
    assert rpc_button() == (
        "Voicecord Max GitHub",
        "https://github.com/0kaneKasegu/Voicecord-Max",
    )
    StateStore(path, "same").save(STATE)  # saving again drops everything that is not ours
    saved = path.read_text()
    assert "elsewhere" not in saved
    assert "localhost" not in saved


def test_nothing_is_saved_without_a_path(tmp_path: Path) -> None:
    store = StateStore(None, "same")
    store.save(STATE)  # no error
    assert store.load() is None
    assert list(tmp_path.iterdir()) == []


def test_a_missing_file_means_no_saved_state(tmp_path: Path) -> None:
    assert StateStore(tmp_path / "absent.json", "same").load() is None


def test_missing_folders_are_created(tmp_path: Path) -> None:
    path = tmp_path / "a" / "b" / "state.json"
    StateStore(path, "same").save(STATE)
    assert StateStore(path, "same").load() == STATE


@pytest.mark.skipif(os.name != "posix", reason="file modes are a POSIX idea")
def test_the_file_is_private_and_no_temporary_file_is_left(tmp_path: Path) -> None:
    path = tmp_path / "state.json"
    store = StateStore(path, "same")
    store.save(STATE)
    store.save(STATE)  # replacing an existing file keeps it private
    assert stat.S_IMODE(os.stat(path).st_mode) == 0o600
    assert list(tmp_path.iterdir()) == [path]


def test_a_changed_configuration_discards_the_saved_state(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    path = tmp_path / "state.json"
    StateStore(path, "before").save(STATE)
    assert StateStore(path, "after").load() is None
    assert "Configuration changed" in caplog.text


def test_the_file_holds_no_secret_and_ties_itself_to_the_configuration(tmp_path: Path) -> None:
    path = tmp_path / "state.json"
    StateStore(path, "fingerprint-1").save(STATE)
    text = path.read_text()
    assert "fingerprint-1" in text
    assert set(json.loads(text)) == {
        "fingerprint",
        "channel_id",
        "self_mute",
        "self_deaf",
        "rpc_enabled",
        "auto_reply",
        "afk",
    }


@pytest.mark.parametrize(
    "content",
    [
        "",
        "{ not json",
        "[]",
        '"text"',
        "null",
        "42",
        '{"fingerprint": "same"}',
        '{"fingerprint": "same", "self_deaf": false}',  # no mute flag
        '{"fingerprint": "same", "self_mute": true}',  # no deafen flag
        '{"fingerprint": "same", "self_mute": true, "self_deaf": false, "afk": "gone"}',
        '{"fingerprint": "same", "self_mute": true, "self_deaf": false, "afk": {"since": 1}}',
    ],
)
def test_an_unusable_file_is_ignored_with_a_warning(
    tmp_path: Path, caplog: pytest.LogCaptureFixture, content: str
) -> None:
    path = tmp_path / "state.json"
    path.write_text(content)
    assert StateStore(path, "same").load() is None
    assert "unreadable state file" in caplog.text or "Configuration changed" in caplog.text


def test_a_directory_in_the_way_is_ignored(tmp_path: Path) -> None:
    path = tmp_path / "state.json"
    path.mkdir()
    assert StateStore(path, "same").load() is None


def test_a_disk_that_cannot_be_written_is_reported_once_and_never_raises(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    blocker = tmp_path / "file-not-folder"
    blocker.write_text("")
    store = StateStore(blocker / "state.json", "same")
    for _ in range(3):
        store.save(STATE)
    warnings = [r for r in caplog.records if "Cannot save state" in r.getMessage()]
    assert len(warnings) == 1
