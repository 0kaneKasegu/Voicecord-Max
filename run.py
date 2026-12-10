#!/usr/bin/env python3
"""Start Voicecord Max with one command on Windows, macOS and Linux.

    python run.py            installs what it needs (first run), asks for your settings, starts
    python run.py --setup    change the settings
    python run.py --check    test the settings against Discord

Only the Python standard library is used here. Everything else goes into the ``.venv`` folder next
to this file, so nothing is installed system-wide and deleting that folder undoes it.
"""

from __future__ import annotations

import hashlib
import os
import shutil
import subprocess
import sys
from pathlib import Path

MIN_PYTHON = (3, 11)
ROOT = Path(__file__).resolve().parent
VENV = ROOT / ".venv"
STAMP = VENV / ".voicecord-max-dependencies"


def fail(message: str) -> None:
    """Print *message* and stop."""
    print(f"\n{message}\n", file=sys.stderr)
    sys.exit(1)


def check_python() -> None:
    if sys.version_info < MIN_PYTHON:
        wanted = "{}.{}".format(*MIN_PYTHON)
        found = "{}.{}".format(*sys.version_info[:2])
        fail(
            f"Voicecord Max needs Python {wanted} or newer, and this is Python {found}.\n"
            "Get the latest Python from https://www.python.org/downloads/ and run this again."
        )


def check_project() -> None:
    """This script starts the app that lives beside it, so it cannot run on its own."""
    missing = [name for name in ("pyproject.toml", "voicecord_max") if not (ROOT / name).exists()]
    if missing:
        fail(
            f"Cannot find {' and '.join(missing)} next to run.py.\n"
            "Download the whole project and run this file from inside its folder."
        )


def read_dependencies() -> list[str]:
    """The ``dependencies`` list of pyproject.toml: the one place the versions are written."""
    import tomllib

    with open(ROOT / "pyproject.toml", "rb") as handle:
        return list(tomllib.load(handle)["project"]["dependencies"])


def venv_python() -> Path:
    """The interpreter inside ``.venv`` (its location depends on the platform)."""
    if os.name == "nt":
        return VENV / "Scripts" / "python.exe"
    return VENV / "bin" / "python"


def interpreter_works(python: Path) -> bool:
    try:
        result = subprocess.run(
            [str(python), "-c", "import sys"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL
        )
    except OSError:
        return False
    return result.returncode == 0


def fingerprint(dependencies: list[str]) -> str:
    return hashlib.sha256("\n".join(sorted(dependencies)).encode()).hexdigest()


def create_venv() -> None:
    import venv

    print("Creating a private Python environment in .venv (first run only)...")
    try:
        venv.EnvBuilder(with_pip=True).create(VENV)
    except (OSError, subprocess.CalledProcessError) as exc:
        shutil.rmtree(VENV, ignore_errors=True)  # never leave a half-built environment behind
        hint = ""
        if sys.platform.startswith("linux"):
            hint = "\nOn Debian or Ubuntu: sudo apt install python3-venv, then run this again."
        fail(f"Could not create the .venv folder ({exc}).{hint}")


def installer(python: Path) -> list[str]:
    """The command that installs into ``.venv``: its own pip, or uv if it was made without one."""
    pip = [str(python), "-m", "pip"]
    quiet = {"stdout": subprocess.DEVNULL, "stderr": subprocess.DEVNULL}
    has_pip = subprocess.run([*pip, "--version"], **quiet).returncode == 0
    if has_pip or subprocess.run([str(python), "-m", "ensurepip"], **quiet).returncode == 0:
        return [*pip, "install", "--disable-pip-version-check", "--quiet"]
    uv = shutil.which("uv")
    if uv:
        return [uv, "pip", "install", "--python", str(python), "--quiet"]
    fail("The .venv folder has no pip. Delete the .venv folder and run this again.")
    return []


def install_dependencies(python: Path) -> None:
    dependencies = read_dependencies()
    wanted = fingerprint(dependencies)
    if STAMP.is_file() and STAMP.read_text().strip() == wanted:
        return  # installed already, and pyproject.toml has not changed since
    print("Installing the dependencies (first run only; this needs an internet connection)...")
    if subprocess.run([*installer(python), *dependencies]).returncode != 0:
        fail(
            "Could not install the dependencies. Check your internet connection and run this "
            "again.\nIf it keeps failing, delete the .venv folder first."
        )
    STAMP.write_text(wanted + "\n")


def ensure_environment() -> Path:
    python = venv_python()
    if python.exists() and not interpreter_works(python):
        shutil.rmtree(VENV, ignore_errors=True)  # copied from another machine, or Python moved
    if not python.exists():
        create_venv()
    install_dependencies(python)
    return python


def launch(python: Path, arguments: list[str]) -> int:
    """Run the app in the environment, from the project folder (where ``.env`` is read)."""
    command = [str(python), "-m", "voicecord_max", *arguments]
    os.chdir(ROOT)
    os.environ.setdefault("PYTHONUTF8", "1")  # emoji and non-Latin names in logs on Windows
    os.environ.setdefault("PYTHONUNBUFFERED", "1")  # log lines appear at once, even when piped
    if os.name != "nt":
        os.execv(command[0], command)  # becomes the app: Ctrl+C and `kill` reach it directly
    # Windows cannot replace the process. Wait for the app, and when Ctrl+C reaches both of us,
    # let it shut down in its own time; a second Ctrl+C forces it.
    process = subprocess.Popen(command)
    interrupts = 0
    while True:
        try:
            return process.wait()
        except KeyboardInterrupt:
            interrupts += 1
            if interrupts > 1:
                process.terminate()


def main(arguments: list[str]) -> int:
    check_python()
    check_project()
    return launch(ensure_environment(), arguments)


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
