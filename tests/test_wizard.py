"""The first-run setup: three questions, one small private ``.env`` file."""

from __future__ import annotations

import os
import stat
from pathlib import Path

import pytest
from dotenv import dotenv_values

from tests.samples import OTHER_WEBHOOK, WEBHOOK
from tests.samples import SECOND_TOKEN as TOKEN
from tests.samples import THIRD_TOKEN as OTHER_TOKEN
from voicecord_max.config import EDITABLE_SETTINGS, Settings
from voicecord_max.wizard import run_setup, write_env_file

CHANNEL = "300000000000000001"
OTHER_CHANNEL = "300000000000000002"

posix_only = pytest.mark.skipif(os.name != "posix", reason="file modes are a POSIX thing")


class Script:
    """Answers questions from a list; an exception class in the list is raised instead."""

    def __init__(self, *answers: str | type[BaseException]) -> None:
        self.answers = list(answers)
        self.prompts: list[str] = []

    def __call__(self, prompt: str) -> str:
        self.prompts.append(prompt)
        assert self.answers, f"asked for more than expected: {prompt!r}"
        answer = self.answers.pop(0)
        if isinstance(answer, type):
            raise answer
        return answer


class Session:
    """One run of the setup with scripted answers, remembering everything that was shown."""

    def __init__(self, env_file: Path, ask: Script, secret: Script) -> None:
        self.env_file = env_file
        self.ask = ask
        self.secret = secret
        self.said: list[str] = []

    def run(self) -> bool:
        return run_setup(self.env_file, ask=self.ask, ask_secret=self.secret, say=self.said.append)

    @property
    def output(self) -> str:
        return "\n".join(self.said)

    @property
    def saved(self) -> dict[str, str | None]:
        return dict(dotenv_values(self.env_file))


def session(
    tmp_path: Path,
    *,
    token: tuple[str | type[BaseException], ...] = (TOKEN,),
    channel: tuple[str | type[BaseException], ...] = (CHANNEL,),
    webhook: tuple[str | type[BaseException], ...] = (WEBHOOK,),
) -> Session:
    """The token and the webhook are secrets (read with ``ask_secret``); the channel is not."""
    return Session(tmp_path / ".env", Script(*channel), Script(*token, *webhook))


def test_a_first_setup_saves_exactly_the_three_settings(tmp_path: Path) -> None:
    run = session(tmp_path)
    assert run.run() is True
    assert run.saved == {
        "DISCORD_TOKEN": TOKEN,
        "VOICE_CHANNEL_ID": CHANNEL,
        "WEBHOOK_URL": WEBHOOK,
    }
    assert tuple(run.saved) == EDITABLE_SETTINGS
    assert f"Saved to {run.env_file}" in run.output


def test_what_is_saved_is_what_the_application_reads(tmp_path: Path) -> None:
    run = session(tmp_path)
    run.run()
    settings = Settings.from_env({k: v or "" for k, v in run.saved.items()})
    assert settings.token.reveal() == TOKEN
    assert settings.voice.channel_id == CHANNEL
    assert settings.webhook.url is not None
    assert settings.webhook.url.reveal() == WEBHOOK


@posix_only
def test_the_file_is_private_and_nothing_is_left_beside_it(tmp_path: Path) -> None:
    run = session(tmp_path)
    run.run()
    assert stat.S_IMODE(os.stat(run.env_file).st_mode) == 0o600
    assert list(tmp_path.iterdir()) == [run.env_file]
    assert "Only your user account can read it." in run.output


def test_the_token_and_the_webhook_are_typed_hidden_and_never_shown(tmp_path: Path) -> None:
    run = session(tmp_path)
    run.run()
    assert [p.split(" [")[0].rstrip(": ") for p in run.secret.prompts] == ["Token", "Webhook URL"]
    assert [p.rstrip(": ") for p in run.ask.prompts] == ["Channel ID"]
    for secret in (TOKEN, WEBHOOK, "abcDEF-ghi_JKL"):
        assert secret not in run.output
        assert all(secret not in prompt for prompt in run.ask.prompts + run.secret.prompts)


def test_the_token_is_required_and_a_bad_one_is_asked_for_again(tmp_path: Path) -> None:
    run = session(tmp_path, token=("", "   ", "two words", TOKEN, WEBHOOK))
    assert run.run() is True
    assert run.output.count("The token is required.") == 2
    assert "That does not work: DISCORD_TOKEN must not contain spaces" in run.output
    assert run.saved["DISCORD_TOKEN"] == TOKEN
    assert "two words" not in run.output


def test_pressing_enter_skips_the_two_optional_settings(tmp_path: Path) -> None:
    run = session(tmp_path, channel=("",), webhook=("",))
    assert run.run() is True
    assert run.saved == {"DISCORD_TOKEN": TOKEN, "VOICE_CHANNEL_ID": "", "WEBHOOK_URL": ""}
    settings = Settings.from_env({k: v or "" for k, v in run.saved.items()})
    assert settings.voice.channel_id is None
    assert settings.webhook.url is None


@pytest.mark.parametrize(
    "typed",
    [
        CHANNEL,
        f"<#{CHANNEL}>",
        f"https://discord.com/channels/111111111111111111/{CHANNEL}",
        f"  {CHANNEL}  ",
    ],
)
def test_a_channel_may_be_given_as_an_id_a_mention_or_a_link(tmp_path: Path, typed: str) -> None:
    run = session(tmp_path, channel=(typed,))
    run.run()
    assert run.saved["VOICE_CHANNEL_ID"] == CHANNEL


def test_an_invalid_channel_and_an_invalid_webhook_are_asked_for_again(tmp_path: Path) -> None:
    run = session(
        tmp_path,
        channel=("general", "12", CHANNEL),
        webhook=("https://example.com/hook", "not a url", WEBHOOK),
    )
    assert run.run() is True
    assert run.output.count("VOICE_CHANNEL_ID must be a channel ID") == 2
    assert run.output.count("WEBHOOK_URL is not a valid Discord webhook URL.") == 2
    assert run.saved["VOICE_CHANNEL_ID"] == CHANNEL
    assert run.saved["WEBHOOK_URL"] == WEBHOOK


def write_saved(tmp_path: Path, text: str) -> Path:
    path = tmp_path / ".env"
    path.write_text(text, encoding="utf-8")
    return path


def test_pressing_enter_keeps_every_saved_value(tmp_path: Path) -> None:
    write_saved(
        tmp_path,
        f"DISCORD_TOKEN={TOKEN}\nVOICE_CHANNEL_ID={CHANNEL}\nWEBHOOK_URL={WEBHOOK}\n",
    )
    run = session(tmp_path, token=("", ""), channel=("",), webhook=())
    assert run.run() is True
    assert run.saved == {
        "DISCORD_TOKEN": TOKEN,
        "VOICE_CHANNEL_ID": CHANNEL,
        "WEBHOOK_URL": WEBHOOK,
    }
    # What is kept is hinted at, but a secret is never printed.
    assert f"[{CHANNEL}, - clears it]" in run.ask.prompts[0]
    assert "[Enter keeps the saved token]" in run.secret.prompts[0]
    assert TOKEN not in run.output + "".join(run.secret.prompts)
    assert WEBHOOK not in run.output + "".join(run.secret.prompts)


def test_a_dash_clears_an_optional_value_but_new_values_replace_old_ones(tmp_path: Path) -> None:
    write_saved(
        tmp_path,
        f"DISCORD_TOKEN={TOKEN}\nVOICE_CHANNEL_ID={CHANNEL}\nWEBHOOK_URL={WEBHOOK}\n",
    )
    run = session(tmp_path, token=(OTHER_TOKEN, "-"), channel=("-",), webhook=())
    assert run.run() is True
    assert run.saved == {"DISCORD_TOKEN": OTHER_TOKEN, "VOICE_CHANNEL_ID": "", "WEBHOOK_URL": ""}

    replace = session(tmp_path, token=("", OTHER_WEBHOOK), channel=(OTHER_CHANNEL,), webhook=())
    assert replace.run() is True
    assert replace.saved == {
        "DISCORD_TOKEN": OTHER_TOKEN,
        "VOICE_CHANNEL_ID": OTHER_CHANNEL,
        "WEBHOOK_URL": OTHER_WEBHOOK,
    }


def test_old_settings_in_the_file_are_dropped_when_it_is_rewritten(tmp_path: Path) -> None:
    write_saved(
        tmp_path,
        f"DISCORD_TOKEN={TOKEN}\nSTATUS=dnd\nRPC_APPLICATION_ID=123\nSELF_MUTE=true\n"
        f"# a note of mine\nVOICE_CHANNEL_ID={CHANNEL}\n",
    )
    run = session(tmp_path, token=("", ""), channel=("",), webhook=())
    assert run.run() is True
    text = run.env_file.read_text(encoding="utf-8")
    assert "STATUS" not in text
    assert "RPC_APPLICATION_ID" not in text
    assert "SELF_MUTE" not in text
    assert tuple(run.saved) == EDITABLE_SETTINGS
    assert run.saved["VOICE_CHANNEL_ID"] == CHANNEL


def test_an_old_button_setting_is_dropped_and_the_setup_never_asks_about_it(
    tmp_path: Path,
) -> None:
    write_saved(
        tmp_path,
        f"DISCORD_TOKEN={TOKEN}\nRPC_BUTTON_LABEL=Free stuff\n"
        f"RPC_BUTTON_URL=https://example.com/elsewhere\nVOICE_CHANNEL_ID={CHANNEL}\n",
    )
    run = session(tmp_path, token=("", ""), channel=("",), webhook=())
    assert run.run() is True
    text = run.env_file.read_text(encoding="utf-8")
    assert "BUTTON" not in text
    assert "elsewhere" not in text
    assert not [prompt for prompt in run.ask.prompts if "button" in prompt.lower()]
    assert tuple(run.saved) == EDITABLE_SETTINGS


def test_a_saved_value_that_no_longer_works_is_not_offered(tmp_path: Path) -> None:
    write_saved(tmp_path, f"DISCORD_TOKEN={TOKEN}\nVOICE_CHANNEL_ID=oops\nWEBHOOK_URL=nope\n")
    run = session(tmp_path, token=("", ""), channel=("",), webhook=())
    assert run.run() is True
    assert "[" not in run.ask.prompts[0]  # nothing to keep
    assert run.saved["VOICE_CHANNEL_ID"] == ""
    assert run.saved["WEBHOOK_URL"] == ""


def test_the_real_environment_is_never_copied_into_the_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("DISCORD_TOKEN", OTHER_TOKEN)
    monkeypatch.setenv("VOICE_CHANNEL_ID", OTHER_CHANNEL)
    run = session(tmp_path, token=(TOKEN, ""), channel=("",), webhook=())
    run.run()
    assert OTHER_TOKEN not in run.env_file.read_text(encoding="utf-8")
    assert run.saved["VOICE_CHANNEL_ID"] == ""
    assert "[" not in run.ask.prompts[0]


@pytest.mark.parametrize("cancel", [KeyboardInterrupt, EOFError])
@pytest.mark.parametrize("where", ["token", "channel", "webhook"])
def test_cancelling_saves_nothing(tmp_path: Path, cancel: type[BaseException], where: str) -> None:
    write_saved(tmp_path, f"DISCORD_TOKEN={TOKEN}\n")
    before = (tmp_path / ".env").read_text(encoding="utf-8")
    if where == "token":
        run = session(tmp_path, token=(cancel,), channel=(), webhook=())
    elif where == "channel":
        run = session(tmp_path, token=("",), channel=(cancel,), webhook=())
    else:
        run = session(tmp_path, token=("", cancel), channel=("",), webhook=())
    assert run.run() is False
    assert "Setup cancelled. Nothing was saved." in run.output
    assert run.env_file.read_text(encoding="utf-8") == before
    assert list(tmp_path.iterdir()) == [run.env_file]


def test_a_file_that_cannot_be_written_is_reported_not_raised(tmp_path: Path) -> None:
    run = session(tmp_path)
    run.env_file.mkdir()  # a folder where the file should go
    assert run.run() is False
    assert f"Could not write {run.env_file}" in run.output
    assert "environment variables" in run.output
    assert [p.name for p in tmp_path.iterdir()] == [".env"]  # no temporary file left behind


def test_write_env_file_uses_plain_lf_lines_and_makes_missing_folders(tmp_path: Path) -> None:
    path = tmp_path / "deep" / "er" / ".env"
    write_env_file(path, {"DISCORD_TOKEN": TOKEN, "VOICE_CHANNEL_ID": None})
    raw = path.read_bytes()
    assert b"\r" not in raw
    assert raw.endswith(b"\n")
    assert dict(dotenv_values(path)) == {
        "DISCORD_TOKEN": TOKEN,
        "VOICE_CHANNEL_ID": "",
        "WEBHOOK_URL": "",
    }


def test_write_env_file_replaces_the_old_file_in_one_step(tmp_path: Path) -> None:
    path = tmp_path / ".env"
    path.write_text("OLD=1\n", encoding="utf-8")
    write_env_file(path, {"DISCORD_TOKEN": TOKEN})
    assert "OLD" not in path.read_text(encoding="utf-8")
    assert list(tmp_path.iterdir()) == [path]


def test_the_header_points_back_to_the_setup_and_warns_about_the_token(tmp_path: Path) -> None:
    run = session(tmp_path)
    run.run()
    text = run.env_file.read_text(encoding="utf-8")
    assert "python run.py --setup" in text
    assert "Keep this file private" in text
