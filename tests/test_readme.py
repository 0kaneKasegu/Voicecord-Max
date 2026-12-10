"""The README says what the owner asked it to say and documents the project as it is now."""

from __future__ import annotations

import re
import tomllib
from pathlib import Path
from unittest.mock import MagicMock

import pytest
from dotenv import dotenv_values

from voicecord_max.commands import CommandRouter
from voicecord_max.config import (
    EDITABLE_SETTINGS,
    RPC_APPLICATION_ID,
    CommandSettings,
    rpc_button,
)

ROOT = Path(__file__).resolve().parent.parent
README = (ROOT / "README.md").read_text(encoding="utf-8")
FLAT = " ".join(README.split())  # Markdown does not care where a paragraph is wrapped

DISCLAIMER = (
    "By using this code, you are automating your Discord Account. "
    "This is against Discord's Terms of Service and Community Guidelines. "
    "If not used properly, your account(s) might get suspended or terminated by Discord. "
    "I, the developer, is not responsible for any consequences that may arise from the use of "
    "this code. "
    "Use this software at your own risk and responsibility."
)
LEARN_MORE = re.compile(
    r"Learn more about Discord's \[Terms of Service\]\(https://discord\.com/terms\) and "
    r"\[Community Guidelines\]\(https://discord\.com/guidelines\) here\."
)
TOKEN_WARNING = (
    "Giving your token to someone else will give them the ability to log into your account "
    "without the password or 2FA."
)

#: The settings version 1 had besides the three that are left; version 2 ignores them.
REMOVED_SETTINGS = (
    "STATUS",
    "SELF_MUTE",
    "SELF_DEAF",
    "PRESENCE_AFK",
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
)


def section(title: str) -> str:
    """The text of the ``## title`` section, up to the next ``##`` heading."""
    match = re.search(
        rf"^## {re.escape(title)}\n(.*?)(?=^## |\Z)", README, re.MULTILINE | re.DOTALL
    )
    assert match is not None, f"no section called {title!r}"
    return match.group(1)


def outside(title: str) -> str:
    """The README without the ``## title`` section."""
    return README.replace(section(title), "")


def anchor(heading: str) -> str:
    """How GitHub turns a heading into the target of a ``#link``."""
    return re.sub(r"[^\w\- ]", "", heading.strip().lower()).replace(" ", "-")


# -- what the owner asked for, word for word ------------------------------------------------------


def test_the_title_is_the_new_name() -> None:
    assert README.startswith("# Voicecord Max\n")


def test_the_disclaimer_is_there_word_for_word() -> None:
    assert DISCLAIMER in FLAT
    assert LEARN_MORE.search(FLAT)


def test_the_disclaimer_is_the_first_section() -> None:
    assert re.findall(r"^## (.+)$", README, re.MULTILINE)[0] == "Disclaimer"


def test_the_token_is_called_out_in_capitals_and_in_a_warning_block() -> None:
    shout = "**DO NOT GIVE YOUR DISCORD TOKENS TO ANYONE.**"
    assert shout in README
    block = re.search(r"^> \[!WARNING\]\n((?:>.*\n?)+)", README, re.MULTILINE)
    assert block is not None
    quoted = " ".join(line.removeprefix(">").strip() for line in block.group(1).splitlines())
    assert quoted == TOKEN_WARNING
    assert README.index(shout) < README.index("> [!WARNING]")
    assert README.index("## Disclaimer") < README.index(shout)
    assert README.index("> [!WARNING]") < README.index("## What it does")


# -- the settings ---------------------------------------------------------------------------------


@pytest.mark.parametrize("name", sorted(dotenv_values(ROOT / ".env.example")))
def test_every_setting_is_documented(name: str) -> None:
    assert f"`{name}`" in README


def test_the_settings_table_lists_the_three_editable_settings_and_nothing_else() -> None:
    rows = re.findall(r"^\| `([A-Z_]+)` \|", section("Settings"), re.MULTILINE)
    assert tuple(rows) == EDITABLE_SETTINGS
    assert set(dotenv_values(ROOT / ".env.example")) == set(EDITABLE_SETTINGS)


@pytest.mark.parametrize("name", REMOVED_SETTINGS)
def test_a_removed_setting_is_mentioned_only_as_removed(name: str) -> None:
    assert f"`{name}`" in section("Upgrading from 1.x")
    assert f"`{name}`" not in outside("Upgrading from 1.x")


def test_the_built_in_values_are_explained_instead() -> None:
    text = section("Settings")
    assert "Everything else is built in" in text
    assert "always shows as online" in text
    assert "`data/state.json`" in text
    assert "`VOICE_CHANNEL_ID`" in text.split("so the new setting wins")[0]  # the reset rule


def test_the_upgrade_notes_say_what_happens_to_an_old_env_file() -> None:
    text = " ".join(section("Upgrading from 1.x").split())
    assert "ignored without an error" in text
    assert "rewrites `.env` with only the three settings that are left" in text
    assert "`vc!status`" in text
    assert "no longer create a Discord application" in text


# -- the token ------------------------------------------------------------------------------------


def test_there_is_a_section_on_getting_the_token_with_the_steps() -> None:
    text = " ".join(section("How to get your Discord token").split())
    for needed in (
        "https://discord.com/app",
        "`F12`",
        "**Network**",
        "`authorization`",
        "Request Headers",
        "`DISCORD_TOKEN=`",
    ):
        assert needed in text
    steps = re.findall(r"^\d+\. ", section("How to get your Discord token"), re.MULTILINE)
    assert len(steps) >= 6


def test_the_token_section_warns_against_pasting_code_and_sharing_the_token() -> None:
    text = " ".join(section("How to get your Discord token").split())
    assert "Never paste code into the browser's console" in text
    assert "Do not post it, commit it or put it in a screenshot" in text
    assert "`Token rejected`" in text


def test_the_token_section_comes_before_the_settings_it_belongs_to() -> None:
    assert README.index("## How to get your Discord token") < README.index("## Settings")
    assert README.index("## Quick start") < README.index("## How to get your Discord token")


# -- installing -----------------------------------------------------------------------------------


def test_every_way_to_start_it_is_explained() -> None:
    quick = section("Quick start")
    for needed in (
        "`start.bat`",
        "`./start.sh`",
        "`python run.py`",
        "--setup",
        "--check",
        "--version",
        "`.venv`",
        "pip install .",
    ):
        assert needed in quick


def test_the_python_version_is_the_one_the_project_requires() -> None:
    project = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    wanted = project["project"]["requires-python"].removeprefix(">=")
    assert f"**Python {wanted} or newer**" in section("Quick start")


def test_the_files_the_quick_start_names_exist() -> None:
    for name in ("start.bat", "start.sh", "run.py", ".env.example", "compose.yaml", "Dockerfile"):
        assert (ROOT / name).is_file()
    assert "`.env.example`" in README


# -- commands, AFK, toggles ------------------------------------------------------------------------


def test_the_examples_from_the_request_are_in_the_command_table() -> None:
    commands = section("Chat commands")
    assert "`vc!afk set status: <text>`" in commands
    assert "for example `vc!afk set status: gone for a day`" in commands
    assert "`vc!afk clear`" in commands
    assert "`vc!toggle rpc [on\\|off]`" in commands
    assert "`vc!toggle autoreply [on\\|off]`" in commands
    assert "30 seconds" in commands


def test_the_afk_section_explains_the_grace_period_and_the_limits() -> None:
    text = " ".join(section("AFK auto-reply").split())
    assert "`vc!afk set status: gone for a day`" in text
    assert "**direct message**" in text
    assert "**mentions you**" in text
    assert "not during the first **30 seconds**" in text
    assert "`vc!toggle autoreply off`" in text
    assert "This is an automatic reply." in text
    assert "at most one answer per chat every 5 minutes" in text
    assert "at most 5 a minute" in text


def test_the_status_command_and_choice_are_gone() -> None:
    assert "`vc!status" not in outside("Upgrading from 1.x")
    # The choice is named only where it is said to be gone: the settings and the upgrade notes.
    rest = outside("Upgrading from 1.x").replace(section("Settings"), "")
    assert not re.search(r"do not disturb|\bdnd\b", rest, re.IGNORECASE)
    assert "no Online, Idle or Do Not Disturb choice" in " ".join(section("Settings").split())


async def test_every_command_in_the_help_list_is_in_the_readme() -> None:
    router = CommandRouter(
        settings=CommandSettings(),
        user_id="100000000000000001",
        rest=MagicMock(),
        voice=MagicMock(),
        presence=MagicMock(),
        afk=MagicMock(clear_grace=30.0),
        describe=lambda: "",
        on_state_change=lambda: None,
    )
    reply = (await router._help(MagicMock())).message
    names = set(re.findall(r"`vc!([a-z]+)", reply))
    assert {"afk", "toggle", "mute", "join", "info"} <= names
    for name in names:
        assert f"`vc!{name}" in section("Chat commands"), name


# -- the rich presence and the webhook -------------------------------------------------------


def test_the_button_is_fixed_and_the_readme_says_it_cannot_be_changed() -> None:
    label, url = rpc_button() or ("", "")
    assert (label, url) == ("Voicecord Max GitHub", "https://github.com/0kaneKasegu/Voicecord-Max")
    text = " ".join(section("Rich presence").split())
    assert f'**Button**: "{label}", which opens the project page, `{url}`' in text
    assert "The button is fixed." in text
    assert "can change them" in text
    assert "shows the activity without a button" in text
    assert "`vc!toggle rpc off`" in text
    assert "never appear in the webhook logs" in text


def test_the_readme_does_not_invite_anyone_to_edit_the_button() -> None:
    assert "DEFAULT_BUTTON" not in README
    assert "google.com" not in README
    for name in ("RPC_BUTTON_LABEL", "RPC_BUTTON_URL"):
        assert name not in outside("Upgrading from 1.x")


def test_no_application_id_is_documented_as_something_to_get_or_set() -> None:
    assert RPC_APPLICATION_ID not in README
    assert "developers/applications" not in README
    assert "Application ID" not in README


def test_the_webhook_section_covers_the_mention_and_the_help_feedback() -> None:
    text = " ".join(section("Webhook logs").split())
    assert "**You are mentioned when something needs you.**" in text
    assert "disconnected from voice" in text
    assert "`@everyone` and roles are never allowed" in text
    assert "**`vc!help` answers in the webhook too.**" in text
    assert "AFK replies" in text  # listed among the events that never ping


# -- the document itself ---------------------------------------------------------------------


def test_every_link_to_a_section_leads_to_a_heading() -> None:
    headings = {anchor(h) for h in re.findall(r"^#{1,6} (.+)$", README, re.MULTILINE)}
    links = re.findall(r"\]\(#([^)]+)\)", README)
    assert links
    for link in links:
        assert link in headings, f"#{link} points at no heading"


def test_every_module_is_in_the_development_table() -> None:
    table = section("Development")
    for path in sorted((ROOT / "voicecord_max").glob("*.py")):
        if path.name != "__init__.py":
            assert f"`{path.name}`" in table, path.name


def test_the_readme_does_not_promise_what_was_not_tried() -> None:
    limits = " ".join(section("Limits and what is not verified").split())
    assert "not run on a real Windows or macOS computer" in limits
    assert "Discord does not document user-account behavior" in limits
    assert "have not been checked as thoroughly" in limits
    assert "how it looks on a profile has not been checked" in limits
