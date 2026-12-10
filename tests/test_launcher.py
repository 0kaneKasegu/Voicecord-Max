"""The one-command start (run.py, start.sh, start.bat) and the files that ship with it."""

from __future__ import annotations

import importlib.util
import os
import re
import shutil
import subprocess
import sys
import tomllib
from pathlib import Path
from types import ModuleType
from typing import Any
from unittest.mock import MagicMock

import pytest
from dotenv import dotenv_values

from voicecord_max.config import EDITABLE_SETTINGS

ROOT = Path(__file__).resolve().parent.parent
posix_only = pytest.mark.skipif(os.name != "posix", reason="file modes are a POSIX thing")


def load_run_script() -> ModuleType:
    spec = importlib.util.spec_from_file_location("voicecord_run_script", ROOT / "run.py")
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.fixture
def run() -> ModuleType:
    return load_run_script()


def done(code: int = 0) -> subprocess.CompletedProcess[bytes]:
    return subprocess.CompletedProcess([], code)


# -- Python version ----------------------------------------------------------------------------


def test_an_old_python_is_turned_away_with_the_download_link(
    run: Any, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(run.sys, "version_info", (3, 10, 12, "final", 0))
    with pytest.raises(SystemExit) as stop:
        run.check_python()
    assert stop.value.code == 1
    err = capsys.readouterr().err
    assert "needs Python 3.11 or newer" in err
    assert "this is Python 3.10" in err
    assert "https://www.python.org/downloads/" in err


def test_the_python_that_runs_the_tests_is_new_enough(run: Any) -> None:
    run.check_python()  # does not raise


def test_the_minimum_matches_the_project(run: Any) -> None:
    project = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    assert project["project"]["requires-python"] == ">={}.{}".format(*run.MIN_PYTHON)
    assert project["tool"]["ruff"]["target-version"] == "py{}{}".format(*run.MIN_PYTHON)


# -- what gets installed -----------------------------------------------------------------------


def test_the_dependencies_come_from_pyproject_and_nowhere_else(run: Any) -> None:
    project = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    assert run.read_dependencies() == project["project"]["dependencies"]
    assert any(name.startswith("aiohttp") for name in run.read_dependencies())


def test_the_fingerprint_changes_with_the_dependencies_and_not_with_their_order(run: Any) -> None:
    assert run.fingerprint(["a>=1", "b>=2"]) == run.fingerprint(["b>=2", "a>=1"])
    assert run.fingerprint(["a>=1", "b>=2"]) != run.fingerprint(["a>=1", "b>=3"])
    assert re.fullmatch(r"[0-9a-f]{64}", run.fingerprint([]))


def test_the_environment_lives_inside_the_project_folder(run: Any) -> None:
    assert run.ROOT == ROOT
    assert run.VENV == ROOT / ".venv"
    assert run.STAMP.parent == run.VENV
    assert ".venv/" in (ROOT / ".gitignore").read_text(encoding="utf-8").splitlines()


def test_the_interpreter_is_found_where_each_platform_keeps_it(
    run: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(run.os, "name", "posix")
    assert run.venv_python() == ROOT / ".venv" / "bin" / "python"
    monkeypatch.setattr(run.os, "name", "nt")
    assert run.venv_python() == ROOT / ".venv" / "Scripts" / "python.exe"


def test_a_working_interpreter_is_recognised_and_a_missing_one_is_not(
    run: Any, tmp_path: Path
) -> None:
    assert run.interpreter_works(Path(sys.executable)) is True
    assert run.interpreter_works(tmp_path / "nothing-here") is False


@posix_only
def test_an_interpreter_that_fails_is_not_a_working_one(run: Any, tmp_path: Path) -> None:
    broken = tmp_path / "python"
    broken.write_text("#!/bin/sh\nexit 1\n")
    broken.chmod(0o755)
    assert run.interpreter_works(broken) is False


def stub_runs(monkeypatch: pytest.MonkeyPatch, run: Any, codes: list[int]) -> list[list[str]]:
    """Make every subprocess.run answer with the next exit code; return what was asked."""
    asked: list[list[str]] = []

    def next_exit_code(command: list[str], **_: Any) -> subprocess.CompletedProcess[bytes]:
        asked.append(command)
        return done(codes.pop(0))

    monkeypatch.setattr(run.subprocess, "run", next_exit_code)
    return asked


PYTHON = Path("/project/.venv/bin/python")
PIP_INSTALL = [str(PYTHON), "-m", "pip", "install", "--disable-pip-version-check", "--quiet"]


def test_the_installer_is_the_environments_own_pip(
    run: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    asked = stub_runs(monkeypatch, run, [0])
    assert run.installer(PYTHON) == PIP_INSTALL
    assert len(asked) == 1  # it only had to ask pip for its version


def test_a_missing_pip_is_fetched_with_ensurepip(run: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    asked = stub_runs(monkeypatch, run, [1, 0])
    assert run.installer(PYTHON) == PIP_INSTALL
    assert asked[1] == [str(PYTHON), "-m", "ensurepip"]


def test_uv_is_the_last_resort(run: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    stub_runs(monkeypatch, run, [1, 1])
    monkeypatch.setattr(run.shutil, "which", lambda name: "/usr/bin/uv" if name == "uv" else None)
    assert run.installer(PYTHON) == [
        "/usr/bin/uv",
        "pip",
        "install",
        "--python",
        str(PYTHON),
        "--quiet",
    ]


def test_no_way_to_install_is_explained(
    run: Any, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    stub_runs(monkeypatch, run, [1, 1])
    monkeypatch.setattr(run.shutil, "which", lambda name: None)
    with pytest.raises(SystemExit):
        run.installer(PYTHON)
    assert "Delete the .venv folder and run this again" in capsys.readouterr().err


class Installs:
    """A stand-in for the installation step that remembers how often it ran."""

    def __init__(self, run: Any, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
        self.run = run
        self.runs: list[list[str]] = []
        self.code = 0
        self.dependencies = ["aiohttp>=3.10,<4", "python-dotenv>=1.0,<2"]
        (tmp_path / ".venv").mkdir()
        monkeypatch.setattr(run, "VENV", tmp_path / ".venv")
        monkeypatch.setattr(run, "STAMP", tmp_path / ".venv" / "stamp")
        monkeypatch.setattr(run, "read_dependencies", lambda: list(self.dependencies))
        monkeypatch.setattr(run, "installer", lambda python: ["installer"])
        monkeypatch.setattr(run.subprocess, "run", self._run)

    def _run(self, command: list[str], **_: Any) -> subprocess.CompletedProcess[bytes]:
        self.runs.append(command)
        return done(self.code)

    def install(self) -> None:
        self.run.install_dependencies(PYTHON)


def test_dependencies_are_installed_once_and_again_only_when_they_change(
    run: Any, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    steps = Installs(run, monkeypatch, tmp_path)
    steps.install()
    assert steps.runs == [["installer", "aiohttp>=3.10,<4", "python-dotenv>=1.0,<2"]]
    steps.install()
    assert len(steps.runs) == 1  # nothing changed: nothing to do, and no internet needed
    steps.dependencies.append("rich>=13")
    steps.install()
    assert len(steps.runs) == 2
    assert steps.runs[1][-1] == "rich>=13"


def test_a_failed_installation_stops_and_is_tried_again_next_time(
    run: Any, monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    steps = Installs(run, monkeypatch, tmp_path)
    steps.code = 1
    with pytest.raises(SystemExit) as stop:
        steps.install()
    assert stop.value.code == 1
    assert "Could not install the dependencies" in capsys.readouterr().err
    assert not run.STAMP.exists()  # so the next start tries again
    steps.code = 0
    steps.install()
    assert run.STAMP.is_file()


# -- creating or repairing the environment -----------------------------------------------------


class Environment:
    def __init__(self, run: Any, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
        self.run = run
        self.venv = tmp_path / ".venv"
        self.python = self.venv / "bin" / "python"
        self.created = 0
        self.installed: list[Path] = []
        self.works = True
        monkeypatch.setattr(run, "VENV", self.venv)
        monkeypatch.setattr(run, "venv_python", lambda: self.python)
        monkeypatch.setattr(run, "interpreter_works", lambda python: self.works)
        monkeypatch.setattr(run, "create_venv", self._create)
        monkeypatch.setattr(run, "install_dependencies", self.installed.append)

    def _create(self) -> None:
        self.created += 1
        self.python.parent.mkdir(parents=True, exist_ok=True)
        self.python.touch()


def test_the_first_start_creates_the_environment_and_installs(
    run: Any, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    env = Environment(run, monkeypatch, tmp_path)
    assert run.ensure_environment() == env.python
    assert env.created == 1
    assert env.installed == [env.python]


def test_a_working_environment_is_left_alone(
    run: Any, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    env = Environment(run, monkeypatch, tmp_path)
    env._create()
    env.created = 0
    marker = env.venv / "keep-me"
    marker.write_text("x")
    assert run.ensure_environment() == env.python
    assert env.created == 0
    assert marker.exists()
    assert env.installed == [env.python]  # it still checks that the dependencies are in place


def test_an_environment_copied_from_another_machine_is_rebuilt(
    run: Any, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    env = Environment(run, monkeypatch, tmp_path)
    env._create()
    env.created = 0
    marker = env.venv / "old-install"
    marker.write_text("x")
    env.works = False
    assert run.ensure_environment() == env.python
    assert env.created == 1
    assert not marker.exists()  # the old folder was removed, not patched up


def test_a_half_built_environment_is_removed_when_creating_it_fails(
    run: Any, monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    venv = tmp_path / ".venv"
    monkeypatch.setattr(run, "VENV", venv)

    class Broken:
        def __init__(self, **_: Any) -> None: ...

        def create(self, target: Path) -> None:
            Path(target).mkdir()
            raise OSError("no space left")

    monkeypatch.setattr("venv.EnvBuilder", Broken)
    with pytest.raises(SystemExit):
        run.create_venv()
    assert not venv.exists()
    assert "Could not create the .venv folder (no space left)" in capsys.readouterr().err


# -- starting the application ------------------------------------------------------------------


@pytest.fixture
def launching(monkeypatch: pytest.MonkeyPatch, run: Any) -> dict[str, Any]:
    """Keep ``launch`` from changing this process: folder, environment and exec are recorded."""
    seen: dict[str, Any] = {"chdir": []}
    monkeypatch.setattr(run.os, "chdir", seen["chdir"].append)
    for name in ("PYTHONUTF8", "PYTHONUNBUFFERED"):
        monkeypatch.setenv(name, "placeholder")  # so that the original state is restored
        monkeypatch.delenv(name)
    return seen


class Replaced(Exception):
    """What a real ``os.execv`` amounts to for the caller: the code after it never runs."""


def stub_execv(run: Any, monkeypatch: pytest.MonkeyPatch) -> list[tuple[str, list[str]]]:
    executed: list[tuple[str, list[str]]] = []

    def execv(path: str, argv: list[str]) -> None:
        executed.append((path, argv))
        raise Replaced

    monkeypatch.setattr(run.os, "execv", execv)
    return executed


@posix_only
def test_on_unix_the_application_replaces_the_launcher(
    run: Any, monkeypatch: pytest.MonkeyPatch, launching: dict[str, Any]
) -> None:
    executed = stub_execv(run, monkeypatch)
    with pytest.raises(Replaced):
        run.launch(PYTHON, ["--check"])
    assert executed == [(str(PYTHON), [str(PYTHON), "-m", "voicecord_max", "--check"])]
    assert launching["chdir"] == [ROOT]  # .env is read from the project folder
    assert os.environ["PYTHONUTF8"] == "1"
    assert os.environ["PYTHONUNBUFFERED"] == "1"


@posix_only
def test_the_users_own_python_settings_are_respected(
    run: Any, monkeypatch: pytest.MonkeyPatch, launching: dict[str, Any]
) -> None:
    monkeypatch.setenv("PYTHONUTF8", "0")
    stub_execv(run, monkeypatch)
    with pytest.raises(Replaced):
        run.launch(PYTHON, [])
    assert os.environ["PYTHONUTF8"] == "0"


def test_on_windows_the_launcher_waits_and_passes_the_exit_code_on(
    run: Any, monkeypatch: pytest.MonkeyPatch, launching: dict[str, Any]
) -> None:
    monkeypatch.setattr(run.os, "name", "nt")
    process = MagicMock()
    process.wait.return_value = 3
    popen = MagicMock(return_value=process)
    monkeypatch.setattr(run.subprocess, "Popen", popen)
    assert run.launch(PYTHON, ["--setup"]) == 3
    popen.assert_called_once_with([str(PYTHON), "-m", "voicecord_max", "--setup"])


def test_on_windows_one_ctrl_c_lets_the_application_shut_down_and_a_second_forces_it(
    run: Any, monkeypatch: pytest.MonkeyPatch, launching: dict[str, Any]
) -> None:
    monkeypatch.setattr(run.os, "name", "nt")
    process = MagicMock()
    process.wait.side_effect = [KeyboardInterrupt, KeyboardInterrupt, 130]
    monkeypatch.setattr(run.subprocess, "Popen", MagicMock(return_value=process))
    assert run.launch(PYTHON, []) == 130
    process.terminate.assert_called_once_with()  # only for the second one


def test_on_windows_a_single_ctrl_c_never_kills_the_application(
    run: Any, monkeypatch: pytest.MonkeyPatch, launching: dict[str, Any]
) -> None:
    monkeypatch.setattr(run.os, "name", "nt")
    process = MagicMock()
    process.wait.side_effect = [KeyboardInterrupt, 0]
    monkeypatch.setattr(run.subprocess, "Popen", MagicMock(return_value=process))
    assert run.launch(PYTHON, []) == 0
    process.terminate.assert_not_called()


def test_main_checks_python_then_prepares_then_launches(
    run: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    steps: list[str] = []
    monkeypatch.setattr(run, "check_python", lambda: steps.append("python"))
    monkeypatch.setattr(run, "check_project", lambda: steps.append("project"))
    monkeypatch.setattr(run, "ensure_environment", lambda: steps.append("environment") or PYTHON)

    def launch(python: Path, arguments: list[str]) -> int:
        steps.append(f"launch {python.name} {' '.join(arguments)}")
        return 7

    monkeypatch.setattr(run, "launch", launch)
    assert run.main(["--check"]) == 7
    assert steps == ["python", "project", "environment", "launch python --check"]


def test_a_too_old_python_stops_before_anything_is_created(
    run: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(run.sys, "version_info", (3, 9, 0, "final", 0))
    monkeypatch.setattr(run, "ensure_environment", MagicMock())
    with pytest.raises(SystemExit):
        run.main([])
    run.ensure_environment.assert_not_called()


# -- the real thing, as far as it can be tried without a network --------------------------------


def test_the_real_project_folder_passes_the_folder_check(run: Any) -> None:
    run.check_project()  # does not raise


def test_run_py_on_its_own_says_it_needs_the_project_and_creates_nothing(
    tmp_path: Path,
) -> None:
    """Someone who downloads only run.py gets one clear sentence, not a traceback."""
    shutil.copy(ROOT / "run.py", tmp_path / "run.py")
    result = subprocess.run(
        [sys.executable, str(tmp_path / "run.py"), "--version"],
        cwd=tmp_path,
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )
    assert result.returncode == 1
    assert "Cannot find pyproject.toml and voicecord_max next to run.py." in result.stderr
    assert "Download the whole project" in result.stderr
    assert "Traceback" not in result.stderr
    assert not (tmp_path / ".venv").exists()  # nothing was set up before it noticed


# -- the files that go with it ------------------------------------------------------------------


def test_the_example_file_has_exactly_the_three_settings_and_all_are_blank() -> None:
    values = dotenv_values(ROOT / ".env.example")
    assert tuple(values) == EDITABLE_SETTINGS
    assert all(value == "" for value in values.values())


def test_every_setting_in_the_example_file_is_explained_right_above_it() -> None:
    lines = (ROOT / ".env.example").read_text(encoding="utf-8").splitlines()
    for name in EDITABLE_SETTINGS:
        index = lines.index(f"{name}=")
        assert lines[index - 1].startswith("#"), name
    assert "How to get your Discord token" in "\n".join(lines)


def test_nothing_in_the_example_file_mentions_a_removed_setting() -> None:
    text = (ROOT / ".env.example").read_text(encoding="utf-8")
    for gone in ("STATUS", "RPC_", "SELF_MUTE", "SELF_DEAF", "STATE_FILE", "COMMAND_", "LOG_LEVEL"):
        assert gone not in text


def test_the_windows_launcher_has_windows_line_endings_throughout() -> None:
    raw = (ROOT / "start.bat").read_bytes()
    assert raw.count(b"\r\n") == raw.count(b"\n") > 10
    assert b"\r\n" in raw
    text = raw.decode("ascii")  # plain ASCII: any code page can run it
    assert "run.py %*" in text  # every argument is passed on
    assert "pause" in text  # a double-clicked window must not vanish on an error


def test_the_unix_launcher_has_unix_line_endings_and_can_be_run() -> None:
    raw = (ROOT / "start.sh").read_bytes()
    assert b"\r" not in raw
    assert raw.startswith(b"#!/bin/sh\n")
    assert b'run.py "$@"' in raw


@posix_only
def test_the_unix_launchers_are_executable() -> None:
    for name in ("start.sh", "run.py"):
        assert os.access(ROOT / name, os.X_OK), f"{name} must be executable (chmod +x)"
    assert (ROOT / "run.py").read_bytes().startswith(b"#!/usr/bin/env python3\n")


@posix_only
def test_start_sh_hands_everything_to_run_py(tmp_path: Path) -> None:
    """Run the real script with a stand-in python that only prints how it was called."""
    folder = tmp_path / "project"
    folder.mkdir()
    shutil.copy(ROOT / "start.sh", folder / "start.sh")
    (folder / "run.py").write_text("")
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    stand_in_python = bin_dir / "python3"
    stand_in_python.write_text('#!/bin/sh\necho "python3 $PWD $@"\n')
    stand_in_python.chmod(0o755)
    result = subprocess.run(
        ["/bin/sh", str(folder / "start.sh"), "--setup", "two words"],
        cwd=tmp_path,
        env={"PATH": f"{bin_dir}:/usr/bin:/bin"},
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == f"python3 {folder.resolve()} run.py --setup two words"


@posix_only
def test_start_sh_says_what_is_missing_when_there_is_no_python(tmp_path: Path) -> None:
    shutil.copy(ROOT / "start.sh", tmp_path / "start.sh")
    result = subprocess.run(
        ["/bin/sh", str(tmp_path / "start.sh")],
        env={"PATH": str(tmp_path / "empty")},
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    assert result.returncode == 1
    assert "Python 3.11 or newer is needed" in result.stderr


def test_git_keeps_the_line_endings_the_launchers_need() -> None:
    rules = (ROOT / ".gitattributes").read_text(encoding="utf-8").splitlines()
    assert "*.bat -text" in rules
    assert "*.sh text eol=lf" in rules
    assert "run.py text eol=lf" in rules


def test_the_image_leaves_the_launchers_out() -> None:
    ignored = (ROOT / ".dockerignore").read_text(encoding="utf-8").splitlines()
    for name in ("run.py", "start.sh", "start.bat", ".env", ".venv", "data/"):
        assert name in ignored


def test_the_state_file_needs_no_setting_in_the_image_or_the_compose_file() -> None:
    dockerfile = (ROOT / "Dockerfile").read_text(encoding="utf-8")
    compose = (ROOT / "compose.yaml").read_text(encoding="utf-8")
    assert "STATE_FILE" not in dockerfile
    assert "STATE_FILE" not in compose
    # data/state.json from the working directory "/" is /data/state.json: the mounted volume.
    assert re.search(r"^WORKDIR /$", dockerfile, re.MULTILINE)
    assert "voicecord-max-data:/data" in compose


def test_the_state_file_is_a_built_in_value_inside_a_data_folder() -> None:
    from voicecord_max.config import STATE_FILE

    assert Path("data") / "state.json" == STATE_FILE
    assert "data/" in (ROOT / ".gitignore").read_text(encoding="utf-8").splitlines()
