"""The names that tie the package, the command line, the image and the project metadata together."""

from __future__ import annotations

import importlib
import importlib.util
import re
import subprocess
import sys
import tomllib
from pathlib import Path

import pytest

import voicecord_max
from voicecord_max.__main__ import build_parser, main

ROOT = Path(__file__).resolve().parent.parent
PROJECT = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))
DOCKERFILE = (ROOT / "Dockerfile").read_text(encoding="utf-8")
VERSION_LINE = f"voicecord-max {voicecord_max.__version__}"


def test_the_project_has_its_new_name_and_the_version_of_the_code() -> None:
    assert PROJECT["project"]["name"] == "voicecord-max"
    assert PROJECT["project"]["version"] == voicecord_max.__version__


def test_the_command_is_voicecord_max_and_it_reaches_the_entry_point() -> None:
    assert PROJECT["project"]["scripts"] == {"voicecord-max": "voicecord_max.__main__:main"}
    module_name, _, function = PROJECT["project"]["scripts"]["voicecord-max"].partition(":")
    assert getattr(importlib.import_module(module_name), function) is main


def test_the_wheel_ships_the_package_and_mypy_checks_it() -> None:
    assert PROJECT["tool"]["hatch"]["build"]["targets"]["wheel"]["packages"] == ["voicecord_max"]
    assert PROJECT["tool"]["mypy"]["files"] == ["voicecord_max"]
    assert (ROOT / "voicecord_max" / "__init__.py").is_file()


def test_the_image_installs_the_package_and_starts_it() -> None:
    assert re.search(r"^COPY voicecord_max \./voicecord_max$", DOCKERFILE, re.MULTILINE)
    start = re.search(r'^CMD \["python", "-m", "([\w.]+)"\]$', DOCKERFILE, re.MULTILINE)
    assert start is not None
    assert start.group(1) == "voicecord_max"
    assert importlib.util.find_spec(start.group(1)) is not None


def test_the_version_option_prints_the_name_and_the_version(
    capsys: pytest.CaptureFixture[str],
) -> None:
    with pytest.raises(SystemExit) as stop:
        main(["--version"])
    assert stop.value.code == 0
    assert capsys.readouterr().out.strip() == VERSION_LINE
    assert build_parser().prog == "voicecord-max"


def test_python_dash_m_starts_the_package_the_way_the_image_does() -> None:
    result = subprocess.run(
        [sys.executable, "-m", "voicecord_max", "--version"],
        cwd=ROOT,
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )
    assert result.returncode == 0
    assert result.stdout.strip() == VERSION_LINE


def test_a_missing_token_is_a_configuration_error(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.delenv("DISCORD_TOKEN", raising=False)
    assert main(["--env-file", str(tmp_path / "absent.env")]) == 2
    assert "DISCORD_TOKEN is not set" in capsys.readouterr().err
