"""The command line: first run, ``--setup``, ``--check`` and what is shown on a bad setting."""

from __future__ import annotations

import io
import os
import subprocess
import sys
from pathlib import Path
from typing import Any, ClassVar
from unittest.mock import MagicMock

import pytest

from tests.samples import SECOND_TOKEN as TOKEN
from tests.samples import WEBHOOK
from voicecord_max import __main__ as cli
from voicecord_max.app import EXIT_CONFIG, EXIT_ERROR, EXIT_OK
from voicecord_max.config import Settings

ROOT = Path(__file__).resolve().parent.parent
CHANNEL = "300000000000000001"


class StubApplication:
    """Stands in for the real application: records how the command line used it."""

    instances: ClassVar[list[StubApplication]] = []
    check_code: ClassVar[int] = EXIT_OK
    run_code: ClassVar[int] = EXIT_OK
    interrupt: ClassVar[bool] = False

    def __init__(self, settings: Settings, redactor: Any) -> None:
        self.settings = settings
        self.redactor = redactor
        self.calls: list[str] = []
        StubApplication.instances.append(self)

    def install_signal_handlers(self) -> None:
        self.calls.append("signals")

    async def run(self) -> int:
        self.calls.append("run")
        if StubApplication.interrupt:
            raise KeyboardInterrupt
        return StubApplication.run_code

    async def check(self) -> int:
        self.calls.append("check")
        return StubApplication.check_code


@pytest.fixture(autouse=True)
def isolated(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """No real settings, no real logging set-up and a stand-in for the application."""
    for name in ("DISCORD_TOKEN", "VOICE_CHANNEL_ID", "WEBHOOK_URL"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.chdir(tmp_path)
    StubApplication.instances = []
    StubApplication.check_code = EXIT_OK
    StubApplication.run_code = EXIT_OK
    StubApplication.interrupt = False
    monkeypatch.setattr(cli, "Application", StubApplication)
    monkeypatch.setattr(cli, "configure_logging", MagicMock())


def terminal(monkeypatch: pytest.MonkeyPatch, *, yes: bool) -> None:
    monkeypatch.setattr(cli, "_interactive", lambda: yes)


def env_file(tmp_path: Path, text: str) -> Path:
    path = tmp_path / ".env"
    path.write_text(text, encoding="utf-8")
    return path


# -- starting and checking ---------------------------------------------------------------------


def test_a_configured_run_starts_the_application_and_hands_back_its_exit_code(
    tmp_path: Path,
) -> None:
    path = env_file(tmp_path, f"DISCORD_TOKEN={TOKEN}\nVOICE_CHANNEL_ID={CHANNEL}\n")
    StubApplication.run_code = EXIT_ERROR
    assert cli.main(["--env-file", str(path)]) == EXIT_ERROR
    (app,) = StubApplication.instances
    assert app.calls == ["signals", "run"]
    assert app.settings.token.reveal() == TOKEN
    assert app.settings.voice.channel_id == CHANNEL


def test_the_check_option_verifies_and_exits_without_running(tmp_path: Path) -> None:
    path = env_file(tmp_path, f"DISCORD_TOKEN={TOKEN}\n")
    StubApplication.check_code = EXIT_ERROR
    assert cli.main(["--check", "--env-file", str(path)]) == EXIT_ERROR
    assert StubApplication.instances[0].calls == ["check"]


def test_real_environment_variables_win_over_the_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = env_file(tmp_path, f"DISCORD_TOKEN={TOKEN}\n")
    monkeypatch.setenv("VOICE_CHANNEL_ID", CHANNEL)
    cli.main(["--env-file", str(path)])
    assert StubApplication.instances[0].settings.voice.channel_id == CHANNEL


def test_the_default_file_is_dot_env_in_the_current_folder(tmp_path: Path) -> None:
    env_file(tmp_path, f"DISCORD_TOKEN={TOKEN}\n")
    assert cli.main([]) == EXIT_OK
    assert StubApplication.instances[0].settings.token.reveal() == TOKEN


def test_ctrl_c_where_the_loop_has_no_signal_handlers_is_a_clean_exit(tmp_path: Path) -> None:
    path = env_file(tmp_path, f"DISCORD_TOKEN={TOKEN}\n")
    StubApplication.interrupt = True
    assert cli.main(["--env-file", str(path)]) == EXIT_OK


def test_the_logging_hides_the_secrets_and_knows_about_the_webhook(tmp_path: Path) -> None:
    webhook = WEBHOOK
    path = env_file(tmp_path, f"DISCORD_TOKEN={TOKEN}\nWEBHOOK_URL={webhook}\n")
    cli.main(["--env-file", str(path)])
    configure = cli.configure_logging
    assert isinstance(configure, MagicMock)
    args, kwargs = configure.call_args
    redactor = args[1]
    assert TOKEN not in redactor(f"leak {TOKEN} and {webhook}")
    assert webhook not in redactor(f"leak {TOKEN} and {webhook}")
    assert kwargs["webhook_level"] is not None


def test_without_a_webhook_there_is_no_webhook_logging(tmp_path: Path) -> None:
    path = env_file(tmp_path, f"DISCORD_TOKEN={TOKEN}\n")
    cli.main(["--env-file", str(path)])
    assert cli.configure_logging.call_args.kwargs["webhook_level"] is None  # type: ignore[attr-defined]


# -- something is wrong with the settings ------------------------------------------------------


@pytest.mark.parametrize(
    ("text", "complaint"),
    [
        (f"DISCORD_TOKEN={TOKEN}\nVOICE_CHANNEL_ID=general\n", "VOICE_CHANNEL_ID must be"),
        (f"DISCORD_TOKEN={TOKEN}\nWEBHOOK_URL=https://example.com\n", "WEBHOOK_URL is not a valid"),
        ("DISCORD_TOKEN=two words\n", "DISCORD_TOKEN must not contain spaces"),
    ],
)
@pytest.mark.parametrize("at_a_terminal", [True, False])
def test_an_invalid_setting_is_reported_and_nothing_starts(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    text: str,
    complaint: str,
    at_a_terminal: bool,
) -> None:
    terminal(monkeypatch, yes=at_a_terminal)
    monkeypatch.setattr(cli, "run_setup", MagicMock(side_effect=AssertionError("no wizard")))
    assert cli.main(["--env-file", str(env_file(tmp_path, text))]) == EXIT_CONFIG
    assert f"Configuration error: {complaint}" in capsys.readouterr().err
    assert StubApplication.instances == []


def test_no_token_and_no_terminal_says_how_to_fix_it_and_asks_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    terminal(monkeypatch, yes=False)
    monkeypatch.setattr(cli, "run_setup", MagicMock(side_effect=AssertionError("no wizard")))
    assert cli.main(["--env-file", str(tmp_path / ".env")]) == EXIT_CONFIG
    err = capsys.readouterr().err
    assert "DISCORD_TOKEN is not set" in err
    assert "--setup" in err
    assert ".env.example" in err
    assert StubApplication.instances == []


# -- the first run at a terminal ---------------------------------------------------------------


def test_the_first_run_at_a_terminal_sets_up_and_then_starts(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    path = tmp_path / ".env"

    def setup(target: Path) -> bool:
        assert target == path
        target.write_text(f"DISCORD_TOKEN={TOKEN}\nVOICE_CHANNEL_ID={CHANNEL}\n", encoding="utf-8")
        return True

    terminal(monkeypatch, yes=True)
    monkeypatch.setattr(cli, "run_setup", setup)
    assert cli.main(["--env-file", str(path)]) == EXIT_OK
    out = capsys.readouterr().out
    assert "No Discord token is set yet" in out
    assert "Starting Voicecord Max..." in out
    (app,) = StubApplication.instances
    assert app.settings.token.reveal() == TOKEN
    assert app.calls == ["signals", "run"]


def test_cancelling_the_first_run_setup_starts_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    terminal(monkeypatch, yes=True)
    monkeypatch.setattr(cli, "run_setup", lambda target: False)
    assert cli.main(["--env-file", str(tmp_path / ".env")]) == EXIT_CONFIG
    assert "Starting Voicecord Max" not in capsys.readouterr().out
    assert StubApplication.instances == []


def test_a_setup_that_leaves_no_token_behind_is_still_an_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    terminal(monkeypatch, yes=True)
    monkeypatch.setattr(cli, "run_setup", lambda target: True)  # claims success, writes nothing
    assert cli.main(["--env-file", str(tmp_path / ".env")]) == EXIT_CONFIG
    assert "DISCORD_TOKEN is not set" in capsys.readouterr().err
    assert StubApplication.instances == []


# -- --setup -----------------------------------------------------------------------------------


def test_the_setup_option_asks_and_exits_without_starting(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    asked: list[Path] = []
    monkeypatch.setattr(cli, "run_setup", lambda target: asked.append(target) or True)
    path = tmp_path / "mine.env"
    assert cli.main(["--setup", "--env-file", str(path)]) == EXIT_OK
    assert asked == [path]
    assert "without --setup" in capsys.readouterr().out
    assert StubApplication.instances == []


def test_a_cancelled_setup_option_is_a_configuration_exit(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(cli, "run_setup", lambda target: False)
    assert cli.main(["--setup", "--env-file", str(tmp_path / ".env")]) == EXIT_CONFIG
    assert "without --setup" not in capsys.readouterr().out


@pytest.mark.skipif(os.name == "nt", reason="the hidden prompt reads the console on Windows")
def test_the_setup_works_for_real_through_a_pipe(tmp_path: Path) -> None:
    """The actual program, started the way ``python run.py --setup`` starts it."""
    path = tmp_path / ".env"
    answers = f"{TOKEN}\n{CHANNEL}\n\n"  # token, channel, no webhook
    result = subprocess.run(
        [sys.executable, "-m", "voicecord_max", "--setup", "--env-file", str(path)],
        cwd=ROOT,
        input=answers,
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )
    assert result.returncode == 0, result.stderr
    assert f"Saved to {path}" in result.stdout
    assert TOKEN not in result.stdout
    saved = path.read_text(encoding="utf-8")
    assert f"DISCORD_TOKEN={TOKEN}" in saved
    assert f"VOICE_CHANNEL_ID={CHANNEL}" in saved
    assert "WEBHOOK_URL=\n" in saved


# -- terminals ---------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("stdin", "stdout", "expected"),
    [(True, True, True), (True, False, False), (False, True, False), (False, False, False)],
)
def test_a_terminal_means_both_input_and_output_are_one(
    monkeypatch: pytest.MonkeyPatch, stdin: bool, stdout: bool, expected: bool
) -> None:
    monkeypatch.setattr(sys, "stdin", MagicMock(isatty=lambda: stdin))
    monkeypatch.setattr(sys, "stdout", MagicMock(isatty=lambda: stdout))
    assert cli._interactive() is expected


def test_closed_or_missing_streams_are_not_terminals(monkeypatch: pytest.MonkeyPatch) -> None:
    closed = io.StringIO()
    closed.close()
    monkeypatch.setattr(sys, "stdin", closed)
    assert cli._interactive() is False
    monkeypatch.setattr(sys, "stdin", None)
    assert cli._interactive() is False


def test_a_character_the_console_cannot_show_is_escaped_not_fatal(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    raw = io.BytesIO()
    console = io.TextIOWrapper(raw, encoding="ascii", errors="strict", write_through=True)
    monkeypatch.setattr(sys, "stdout", console)
    monkeypatch.setattr(sys, "stderr", io.TextIOWrapper(io.BytesIO(), encoding="ascii"))
    with pytest.raises(UnicodeEncodeError):
        console.write("\U0001f4a4")  # what a legacy Windows console does with it
    cli._make_console_safe()
    console.write("\U0001f4a4 caf\u00e9")
    assert raw.getvalue().endswith(b"\\U0001f4a4 caf\\xe9")


def test_streams_that_cannot_be_reconfigured_are_left_alone(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(sys, "stdout", io.StringIO())  # has no reconfigure()
    broken = MagicMock()
    broken.reconfigure.side_effect = ValueError("cannot switch now")
    monkeypatch.setattr(sys, "stderr", broken)
    cli._make_console_safe()  # must not raise
    broken.reconfigure.assert_called_once_with(errors="backslashreplace")
