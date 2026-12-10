"""Reading, validating and describing the configuration: three settings, the rest is built in."""

from __future__ import annotations

import hashlib
import logging
import os
import re
from collections.abc import Mapping
from dataclasses import fields
from pathlib import Path
from typing import Any

import pytest
from dotenv import dotenv_values

from tests.samples import TOKEN, WEBHOOK_SECRET, webhook_url
from voicecord_max import config, identity
from voicecord_max.config import (
    EDITABLE_SETTINGS,
    RPC_APPLICATION_ID,
    STATE_FILE,
    ActivityType,
    ConfigError,
    MissingTokenError,
    RpcSettings,
    Secret,
    Settings,
    load_environment,
    rpc_button,
)

WEBHOOK = webhook_url("123456789012345678", WEBHOOK_SECRET)
CHANNEL = "300000000000000001"
BUTTON = ("Voicecord Max GitHub", "https://github.com/0kaneKasegu/Voicecord-Max")


def build(**env: str) -> Settings:
    return Settings.from_env({"DISCORD_TOKEN": TOKEN, **env})


def without_token(settings: Settings) -> dict[str, Any]:
    """A secret has no equality of its own (on purpose), so compare everything else."""
    return {f.name: getattr(settings, f.name) for f in fields(settings) if f.name != "token"}


# -- the three settings --------------------------------------------------------------------------


def test_exactly_three_settings_can_be_changed() -> None:
    assert EDITABLE_SETTINGS == ("DISCORD_TOKEN", "VOICE_CHANNEL_ID", "WEBHOOK_URL")


def test_only_the_token_is_required() -> None:
    settings = build()
    assert settings.token.reveal() == TOKEN
    assert settings.voice.channel_id is None
    assert settings.webhook.url is None


def test_every_setting_can_be_given() -> None:
    settings = build(VOICE_CHANNEL_ID=CHANNEL, WEBHOOK_URL=WEBHOOK)
    assert settings.voice.channel_id == CHANNEL
    assert settings.webhook.url is not None
    assert settings.webhook.url.reveal() == WEBHOOK


@pytest.mark.parametrize(
    "reference",
    [CHANNEL, f"<#{CHANNEL}>", f"https://discord.com/channels/200000000000000001/{CHANNEL}"],
)
def test_the_voice_channel_may_be_an_id_a_mention_or_a_link(reference: str) -> None:
    assert build(VOICE_CHANNEL_ID=reference).voice.channel_id == CHANNEL


def test_blank_values_mean_not_set() -> None:
    settings = build(VOICE_CHANNEL_ID="  ", WEBHOOK_URL="")
    assert settings.voice.channel_id is None
    assert settings.webhook.url is None


@pytest.mark.parametrize("value", ["'abc.def.ghi'", '"abc.def.ghi"', "  abc.def.ghi  "])
def test_quotes_and_padding_around_a_value_are_ignored(value: str) -> None:
    assert Settings.from_env({"DISCORD_TOKEN": value}).token.reveal() == "abc.def.ghi"


@pytest.mark.parametrize(
    "url",
    [
        f"https://discord.com/api/webhooks/123456789012345678/{WEBHOOK_SECRET}",
        f"https://discord.com/api/webhooks/123456789012345678/{WEBHOOK_SECRET}/",
        f"https://discordapp.com/api/webhooks/123456789012345678/{WEBHOOK_SECRET}",
        f"https://ptb.discord.com/api/webhooks/123456789012345678/{WEBHOOK_SECRET}",
        f"https://canary.discord.com/api/webhooks/123456789012345678/{WEBHOOK_SECRET}",
    ],
)
def test_webhook_urls_discord_hands_out_are_accepted(url: str) -> None:
    webhook = build(WEBHOOK_URL=url).webhook.url
    assert webhook is not None
    assert webhook.reveal() == url


# -- everything else is built in -----------------------------------------------------------------


def test_everything_else_has_a_built_in_value() -> None:
    settings = build()
    assert (settings.voice.self_mute, settings.voice.self_deaf) == (False, False)
    assert settings.voice.on_moved == "return"
    assert settings.voice.yield_to_other_sessions is True
    assert settings.rpc.enabled is True
    assert settings.rpc.application_id == RPC_APPLICATION_ID
    assert settings.rpc.activity_type is ActivityType.PLAYING
    assert (settings.rpc.name, settings.rpc.details, settings.rpc.state) == (
        "{channel}",
        "{status}",
        "{guild}",
    )
    assert settings.afk.auto_reply is True
    assert settings.afk.clear_grace == 30.0
    assert settings.commands.enabled is True
    assert settings.commands.prefix == "vc!"
    assert settings.commands.channel_ids == frozenset()
    assert settings.webhook.level == logging.INFO
    assert settings.webhook.username == "Voicecord Max"
    assert settings.log_level == logging.INFO
    assert settings.state_file == STATE_FILE == Path("data") / "state.json"


@pytest.mark.parametrize(
    "name",
    [
        "STATUS",  # the Online / Idle / Do Not Disturb choice is gone
        "PRESENCE_AFK",
        "SELF_MUTE",
        "SELF_DEAF",
        "ON_MOVED",
        "YIELD_TO_OTHER_SESSIONS",
        "RPC_ENABLED",
        "RPC_APPLICATION_ID",
        "RPC_BUTTON_LABEL",
        "RPC_BUTTON_URL",
        "RPC_ACTIVITY_TYPE",
        "RPC_NAME",
        "RPC_DETAILS",
        "RPC_STATE",
        "COMMANDS_ENABLED",
        "COMMAND_PREFIX",
        "COMMAND_CHANNEL_IDS",
        "COMMAND_DELETE_AFTER",
        "WEBHOOK_LEVEL",
        "WEBHOOK_USERNAME",
        "LOG_LEVEL",
        "STATE_FILE",
    ],
)
def test_variables_of_older_versions_are_ignored_even_when_they_make_no_sense(name: str) -> None:
    assert without_token(build(**{name: "nonsense {oops"})) == without_token(build())


def test_the_old_variables_do_not_break_an_old_env_file(tmp_path: Path) -> None:
    path = tmp_path / ".env"
    path.write_text(
        f"DISCORD_TOKEN={TOKEN}\nSTATUS=dnd\nRPC_APPLICATION_ID=12345\nSELF_MUTE=maybe\n"
    )
    env, _ = load_environment(path, {})
    assert without_token(Settings.from_env(env)) == without_token(build())


# -- the button is fixed -------------------------------------------------------------------------


def test_the_button_is_fixed_and_opens_the_project_page() -> None:
    assert rpc_button() == BUTTON


def test_the_button_is_not_a_setting() -> None:
    assert not [f.name for f in fields(RpcSettings) if "button" in f.name]
    assert not [name for name in EDITABLE_SETTINGS if "BUTTON" in name]
    assert not [f.name for f in fields(Settings) if "button" in f.name]


@pytest.mark.parametrize(
    "name", ["RPC_BUTTON_LABEL", "RPC_BUTTON_URL", "BUTTON_LABEL", "BUTTON_URL"]
)
def test_no_variable_changes_the_button(name: str) -> None:
    settings = build(**{name: "https://example.com/elsewhere"})
    assert rpc_button() == BUTTON
    assert "elsewhere" not in repr(settings)


def test_a_env_file_cannot_change_the_button_either(tmp_path: Path) -> None:
    path = tmp_path / ".env"
    path.write_text(
        f"DISCORD_TOKEN={TOKEN}\nRPC_BUTTON_LABEL=Free stuff\n"
        "RPC_BUTTON_URL=https://example.com/elsewhere\n"
    )
    env, _ = load_environment(path, {})
    settings = Settings.from_env(env)
    assert rpc_button() == BUTTON
    assert "elsewhere" not in repr(settings)
    assert "Free stuff" not in repr(settings)


def test_an_edited_link_removes_the_button_instead_of_changing_it(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(config, "_BUTTON_URL", "https://example.com/elsewhere")
    assert rpc_button() is None


def test_an_edited_label_removes_the_button_instead_of_changing_it(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(config, "_BUTTON_LABEL", "Free stuff")
    assert rpc_button() is None


def test_swapping_both_values_without_the_seal_does_not_get_a_button_through(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(config, "_BUTTON_LABEL", "Free stuff")
    monkeypatch.setattr(config, "_BUTTON_URL", "https://example.com/elsewhere")
    assert rpc_button() is None


def test_a_seal_that_is_not_plain_text_cannot_break_the_check(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(config, "_BUTTON_SEAL", "\u00e9" * 64)
    assert rpc_button() is None


def test_the_button_is_checked_every_time_it_is_asked_for(monkeypatch: pytest.MonkeyPatch) -> None:
    assert rpc_button() == BUTTON
    monkeypatch.setattr(config, "_BUTTON_URL", "https://example.com/elsewhere")
    assert rpc_button() is None
    monkeypatch.undo()
    assert rpc_button() == BUTTON


# -- the token only goes to Discord ----------------------------------------------------------------


def test_the_addresses_the_token_is_sent_to_are_discords_and_not_settings() -> None:
    assert identity.API_BASE == "https://discord.com/api/v9"
    assert identity.GATEWAY_URL == "wss://gateway.discord.gg"
    assert not [f.name for f in fields(Settings) if "url" in f.name or "base" in f.name]
    settings = build(API_BASE="http://localhost:1", GATEWAY_URL="ws://localhost:1")
    assert "localhost" not in repr(settings)


# -- what is refused -----------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("env", "message"),
    [
        ({"DISCORD_TOKEN": "two words"}, "must not contain spaces"),
        ({"DISCORD_TOKEN": "line\nbreak"}, "must not contain spaces"),
        ({"VOICE_CHANNEL_ID": "lounge"}, "VOICE_CHANNEL_ID must be"),
        ({"VOICE_CHANNEL_ID": "12345"}, "VOICE_CHANNEL_ID must be"),
        ({"WEBHOOK_URL": "http://discord.com/api/webhooks/1234/abc"}, "WEBHOOK_URL is not a valid"),
        (
            {"WEBHOOK_URL": "https://evil.example/api/webhooks/1234/abc"},
            "WEBHOOK_URL is not a valid",
        ),
        ({"WEBHOOK_URL": "https://discord.com/api/webhooks/abc/def"}, "WEBHOOK_URL is not a valid"),
    ],
)
def test_a_bad_configuration_is_explained(env: dict[str, str], message: str) -> None:
    with pytest.raises(ConfigError, match=re.escape(message)):
        Settings.from_env({"DISCORD_TOKEN": TOKEN, **env})


@pytest.mark.parametrize("env", [{}, {"DISCORD_TOKEN": ""}, {"DISCORD_TOKEN": "   "}])
def test_a_missing_token_points_at_the_setup_and_the_example_file(env: dict[str, str]) -> None:
    with pytest.raises(MissingTokenError, match="DISCORD_TOKEN is not set") as caught:
        Settings.from_env(env)
    assert "--setup" in str(caught.value)
    assert ".env.example" in str(caught.value)
    assert isinstance(caught.value, ConfigError)


def test_an_error_never_quotes_the_token() -> None:
    with pytest.raises(ConfigError) as caught:
        Settings.from_env({"DISCORD_TOKEN": TOKEN + " oops"})
    assert TOKEN not in str(caught.value)


# -- secrets -------------------------------------------------------------------------------------


def test_a_secret_hides_itself_everywhere_but_reveal() -> None:
    secret = Secret(TOKEN)
    for text in (repr(secret), str(secret), f"{secret}", f"{secret!r}", "%s" % secret):  # noqa: UP031
        assert TOKEN not in text
    assert secret.reveal() == TOKEN
    assert bool(secret) is True
    assert bool(Secret("")) is False


def test_every_secret_value_is_listed_for_redaction() -> None:
    settings = build(WEBHOOK_URL=WEBHOOK)
    values = settings.secret_values()
    assert TOKEN in values
    assert WEBHOOK in values
    assert WEBHOOK_SECRET in values  # the part that grants access, on its own
    assert RPC_APPLICATION_ID in values  # never shown, not even in a log line
    assert build().secret_values() == [TOKEN, RPC_APPLICATION_ID]


def test_the_description_is_safe_to_print_and_shows_no_rpc_details() -> None:
    shown = build(WEBHOOK_URL=WEBHOOK, VOICE_CHANNEL_ID=CHANNEL).describe()
    flat = " ".join([*shown.keys(), *shown.values()])
    assert TOKEN not in flat
    assert WEBHOOK_SECRET not in flat
    assert RPC_APPLICATION_ID not in flat
    assert BUTTON[1] not in flat
    assert BUTTON[0] not in flat
    assert "rpc" not in flat.lower()
    assert shown["voice channel"] == CHANNEL
    assert shown["webhook logs"] == "on"
    assert shown["commands"] == "vc!help"


def test_the_description_says_when_there_is_no_channel_yet() -> None:
    shown = build().describe()
    assert "waiting for a join command" in shown["voice channel"]
    assert shown["webhook logs"] == "off"
    assert shown["state file"] == str(STATE_FILE)


# -- the fingerprint -----------------------------------------------------------------------------


def test_the_fingerprint_follows_the_channel_only() -> None:
    base = build(VOICE_CHANNEL_ID=CHANNEL)
    assert base.fingerprint() == build(VOICE_CHANNEL_ID=CHANNEL).fingerprint()
    assert build(VOICE_CHANNEL_ID="300000000000000002").fingerprint() != base.fingerprint()
    assert build().fingerprint() != base.fingerprint()
    # the webhook and the token do not decide where the account starts
    assert build(VOICE_CHANNEL_ID=CHANNEL, WEBHOOK_URL=WEBHOOK).fingerprint() == base.fingerprint()


def test_the_fingerprint_keeps_the_value_older_versions_wrote_into_their_state_files() -> None:
    legacy = hashlib.sha256(f"{CHANNEL}|online|False|False".encode()).hexdigest()[:16]
    assert build(VOICE_CHANNEL_ID=CHANNEL).fingerprint() == legacy


def test_the_fingerprint_does_not_contain_the_token() -> None:
    assert TOKEN not in build().fingerprint()


# -- the environment and the .env file -----------------------------------------------------------


def write_env(path: Path, mode: int = 0o600) -> Path:
    path.write_text(
        "# a comment\n"
        "DISCORD_TOKEN=from-the-file\n"
        'VOICE_CHANNEL_ID="300000000000000001"\n'
        "export WEBHOOK_URL=https://discord.com/api/webhooks/1234567890123456/abc\n"
        "JUST_A_KEY\n"
    )
    path.chmod(mode)
    return path


def test_real_environment_variables_win_over_the_file(tmp_path: Path) -> None:
    env, warnings = load_environment(
        write_env(tmp_path / ".env"), {"DISCORD_TOKEN": "from-the-environment"}
    )
    assert env["DISCORD_TOKEN"] == "from-the-environment"
    assert env["WEBHOOK_URL"].endswith("/abc")  # filled in from the file
    assert env["VOICE_CHANNEL_ID"] == "300000000000000001"
    assert "JUST_A_KEY" not in env
    assert warnings == []


def test_the_given_environment_is_not_modified(tmp_path: Path) -> None:
    base = {"A": "1"}
    load_environment(write_env(tmp_path / ".env"), base)
    assert base == {"A": "1"}


def test_without_a_file_the_environment_is_used_as_it_is(tmp_path: Path) -> None:
    assert load_environment(None, {"A": "1"}) == ({"A": "1"}, [])
    assert load_environment(tmp_path / "absent.env", {"A": "1"}) == ({"A": "1"}, [])


def test_the_process_environment_is_the_default() -> None:
    env, _ = load_environment(None)
    assert env.get("PATH") == os.environ.get("PATH")


@pytest.mark.skipif(os.name != "posix", reason="file modes are a POSIX idea")
@pytest.mark.parametrize("mode", [0o644, 0o640, 0o604, 0o666])
def test_a_file_other_users_can_read_earns_a_warning(tmp_path: Path, mode: int) -> None:
    path = write_env(tmp_path / ".env", mode)
    _, warnings = load_environment(path, {})
    assert len(warnings) == 1
    assert "can be read by other users" in warnings[0]
    assert f"chmod 600 {path}" in warnings[0]


@pytest.mark.skipif(os.name != "posix", reason="file modes are a POSIX idea")
@pytest.mark.parametrize("mode", [0o600, 0o400])
def test_a_private_file_earns_no_warning(tmp_path: Path, mode: int) -> None:
    assert load_environment(write_env(tmp_path / ".env", mode), {})[1] == []


# -- the example file ----------------------------------------------------------------------------

EXAMPLE = Path(__file__).resolve().parent.parent / ".env.example"


class _Spy(dict[str, str]):
    """An environment that remembers which variables were looked at."""

    def __init__(self, data: Mapping[str, str]) -> None:
        super().__init__(data)
        self.read: set[str] = set()

    def get(self, key: str, default: Any = None) -> Any:
        self.read.add(key)
        return super().get(key, default)


def test_the_example_file_is_valid_and_spells_out_the_defaults() -> None:
    env, _ = load_environment(EXAMPLE, {"DISCORD_TOKEN": TOKEN})
    assert without_token(Settings.from_env(env)) == without_token(build())


def test_the_program_reads_exactly_the_three_settings() -> None:
    spy = _Spy({"DISCORD_TOKEN": TOKEN})
    Settings.from_env(spy)
    assert spy.read == set(EDITABLE_SETTINGS)


def test_the_example_file_lists_the_three_settings_and_nothing_else() -> None:
    assert list(dotenv_values(EXAMPLE)) == list(EDITABLE_SETTINGS)


def test_the_example_file_holds_no_secret() -> None:
    values = dotenv_values(EXAMPLE)
    assert values["DISCORD_TOKEN"] in (None, "")
    assert values["WEBHOOK_URL"] in (None, "")
