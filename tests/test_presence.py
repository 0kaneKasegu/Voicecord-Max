"""The rich presence: what the profile shows, and how updates reach Discord."""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from dataclasses import dataclass
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import aiohttp
import pytest

from tests.helpers import eventually, never
from voicecord_max import config
from voicecord_max.config import RPC_APPLICATION_ID, ActivityType, RpcSettings
from voicecord_max.gateway import OP_PRESENCE_UPDATE
from voicecord_max.models import CallInfo, ChannelInfo, GuildInfo
from voicecord_max.presence import PresenceManager, build_activity
from voicecord_max.rest import DiscordHTTPError, DiscordREST

APPLICATION_ID = "999000999000999000"
BUTTON_LABEL = "Voicecord Max GitHub"
BUTTON_URL = "https://github.com/0kaneKasegu/Voicecord-Max"
ICON_ASSET = "mp:external/abc123/https/cdn.discordapp.com/icons/200000000000000001/a1b2.png"
GUILD = GuildInfo("200000000000000001", "Test Server", "a1b2")
VOICE = ChannelInfo("300000000000000001", "200000000000000001", "Lounge", 2)
STAGE = ChannelInfo("300000000000000003", "200000000000000001", "Town Hall", 13)
STARTED = 1_700_000_000.5


def call_for(
    *,
    channel: ChannelInfo = VOICE,
    guild: GuildInfo = GUILD,
    status: str | None = "Lo-fi",
    started_at: float = STARTED,
) -> CallInfo:
    return CallInfo(guild=guild, channel=channel, status=status, started_at=started_at)


def activity_for(
    call: CallInfo | None = None, *, image: str | None = None, **rpc: Any
) -> dict[str, Any]:
    return build_activity(call or call_for(), RpcSettings(**rpc), large_image=image)


# -- what the profile shows -----------------------------------------------------------------------


def test_the_default_activity_names_the_channel_its_status_and_the_server() -> None:
    assert activity_for() == {
        "type": 0,
        "name": "Lounge",
        "details": "Lo-fi",
        "state": "Test Server",
        "timestamps": {"start": 1_700_000_000_500},
        "application_id": RPC_APPLICATION_ID,
        "buttons": [BUTTON_LABEL],
        "metadata": {"button_urls": [BUTTON_URL]},
    }


def test_the_server_icon_becomes_the_large_image_with_the_server_name_as_caption() -> None:
    result = activity_for(image=ICON_ASSET, application_id=APPLICATION_ID)
    assert result["assets"] == {"large_image": ICON_ASSET, "large_text": "Test Server"}
    assert result["application_id"] == APPLICATION_ID


def test_without_an_icon_there_is_no_assets_block() -> None:
    assert "assets" not in activity_for(application_id=APPLICATION_ID)


def test_the_icon_caption_is_cut_to_fit() -> None:
    long_name = GuildInfo(GUILD.id, "S" * 300, GUILD.icon)
    caption = activity_for(call_for(guild=long_name), image=ICON_ASSET)["assets"]["large_text"]
    assert len(caption) == 128
    assert caption.endswith("\u2026")


# -- the button ------------------------------------------------------------------------------------


def test_the_button_is_sent_as_a_label_with_its_link_in_the_metadata() -> None:
    result = activity_for(application_id=APPLICATION_ID)
    assert result["buttons"] == [BUTTON_LABEL]
    assert result["metadata"] == {"button_urls": [BUTTON_URL]}


def test_the_built_in_application_is_used_unless_another_one_is_given() -> None:
    assert activity_for()["application_id"] == RPC_APPLICATION_ID
    assert activity_for(application_id=APPLICATION_ID)["application_id"] == APPLICATION_ID


def test_the_button_cannot_be_given_through_the_settings() -> None:
    with pytest.raises(TypeError):
        RpcSettings(button_label="Star it", button_url="https://example.com/me")  # type: ignore[call-arg]
    with pytest.raises(TypeError):
        RpcSettings(button_url=None)  # type: ignore[call-arg]


def test_the_button_does_not_depend_on_the_server_icon() -> None:
    with_icon = activity_for(image=ICON_ASSET, application_id=APPLICATION_ID)
    without_icon = activity_for(application_id=APPLICATION_ID)
    for result in (with_icon, without_icon):
        assert result["buttons"] == [BUTTON_LABEL]
        assert result["metadata"] == {"button_urls": [BUTTON_URL]}


def test_an_edited_link_leaves_the_button_out_and_shows_nothing_else_in_its_place(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(config, "_BUTTON_URL", "https://example.com/elsewhere")
    result = activity_for(application_id=APPLICATION_ID)
    assert "buttons" not in result
    assert "metadata" not in result
    assert "elsewhere" not in json.dumps(result)
    assert result["application_id"] == APPLICATION_ID  # the rest of the activity is untouched


def test_an_edited_label_leaves_the_button_out_too(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(config, "_BUTTON_LABEL", "Free stuff")
    result = activity_for()
    assert "buttons" not in result
    assert "Free stuff" not in json.dumps(result)


def test_the_activity_with_a_button_can_be_sent_as_json() -> None:
    result = activity_for(call_for(channel=STAGE), image=ICON_ASSET, application_id=APPLICATION_ID)
    assert json.loads(json.dumps(result)) == result


@pytest.mark.parametrize(
    ("kind", "number"),
    [
        (ActivityType.PLAYING, 0),
        (ActivityType.LISTENING, 2),
        (ActivityType.WATCHING, 3),
        (ActivityType.COMPETING, 5),
    ],
)
def test_the_activity_type_decides_the_verb_discord_shows(kind: ActivityType, number: int) -> None:
    assert activity_for(activity_type=kind)["type"] == number


def test_a_stage_channel_shows_its_topic_and_falls_back_to_the_kind_of_channel() -> None:
    topic = activity_for(call_for(channel=STAGE, status="Weekly town hall"))
    assert (topic["name"], topic["details"]) == ("Town Hall", "Weekly town hall")
    assert activity_for(call_for(channel=STAGE, status=None))["details"] == "In a stage channel"


@pytest.mark.parametrize("status", [None, "", "   ", "x"])
def test_a_missing_or_too_short_status_falls_back_to_the_kind_of_channel(
    status: str | None,
) -> None:
    assert activity_for(call_for(status=status))["details"] == "In a voice channel"


def test_a_name_template_that_renders_to_nothing_falls_back_to_the_channel_name() -> None:
    assert activity_for(call_for(status=None), name="{status}")["name"] == "Lounge"


@pytest.mark.parametrize(
    ("template", "status"), [("", "Lo-fi"), ("{status}", None), ("{status}", "  ")]
)
def test_an_empty_state_line_is_left_out(template: str, status: str | None) -> None:
    assert "state" not in activity_for(call_for(status=status), state=template)


def test_templates_can_use_every_placeholder() -> None:
    result = activity_for(
        name="{kind}: {channel}", details="{status} on {guild}", state="{channel}/{guild}"
    )
    assert result["name"] == "voice channel: Lounge"
    assert result["details"] == "Lo-fi on Test Server"
    assert result["state"] == "Lounge/Test Server"


def test_text_that_comes_from_discord_is_never_treated_as_a_template() -> None:
    tricky = ChannelInfo(VOICE.id, VOICE.guild_id, "{guild} {0} {status}", 2)
    result = activity_for(call_for(channel=tricky, status="{channel}"))
    assert result["name"] == "{guild} {0} {status}"
    assert result["details"] == "{channel}"


@pytest.mark.parametrize(
    ("status", "shown"),
    [
        ("  Lo-fi \n beats\t24/7 ", "Lo-fi beats 24/7"),
        ("x" * 128, "x" * 128),
        ("x" * 129, "x" * 127 + "\u2026"),
        ("xy", "xy"),
        ("\U0001f3b5 Lo-fi", "\U0001f3b5 Lo-fi"),
    ],
)
def test_text_is_one_line_and_at_most_128_characters(status: str, shown: str) -> None:
    assert activity_for(call_for(status=status))["details"] == shown


def test_the_call_timer_starts_when_the_call_started() -> None:
    assert activity_for(call_for(started_at=STARTED))["timestamps"] == {"start": 1_700_000_000_500}
    assert activity_for(call_for(started_at=STARTED + 3600))["timestamps"] == {
        "start": 1_700_003_600_500
    }


def test_a_new_status_text_does_not_restart_the_timer() -> None:
    first = activity_for(call_for(status="one"))
    second = activity_for(call_for(status="two"))
    assert first["timestamps"] == second["timestamps"]


# -- pushing it to Discord -------------------------------------------------------------------------


@dataclass
class Rig:
    manager: PresenceManager
    rest: AsyncMock
    gateway: MagicMock

    @property
    def payloads(self) -> list[dict[str, Any]]:
        """Every presence handed to the gateway so far, oldest first."""
        return [call.args[1] for call in self.gateway.send.await_args_list]

    @property
    def last(self) -> dict[str, Any]:
        return self.payloads[-1]


def make_rig(
    *,
    rpc: RpcSettings | None = None,
    rpc_enabled: bool = True,
    debounce: float = 0.0,
    bound: bool = True,
) -> Rig:
    rest = AsyncMock(spec=DiscordREST)
    rest.create_external_asset.return_value = ICON_ASSET
    gateway = MagicMock()
    gateway.send = AsyncMock(return_value=True)
    manager = PresenceManager(
        rest=rest,
        rpc=rpc or RpcSettings(application_id=APPLICATION_ID),
        rpc_enabled=rpc_enabled,
        debounce=debounce,
    )
    if bound:
        manager.bind(gateway)
    return Rig(manager, rest, gateway)


@asynccontextmanager
async def started(**options: Any) -> AsyncIterator[Rig]:
    rig = make_rig(**options)
    rig.manager.start()
    try:
        yield rig
    finally:
        await rig.manager.stop()


async def push(rig: Rig, call: CallInfo | None) -> dict[str, Any]:
    """Change the call, wait for the presence that follows, and return it."""
    before = len(rig.payloads)
    rig.manager.set_call(call)
    await eventually(lambda: len(rig.payloads) > before, message="the presence push")
    return rig.last


def details(payload: dict[str, Any]) -> str:
    return str(payload["activities"][0]["details"])


def test_the_account_is_always_announced_as_online_and_never_as_afk() -> None:
    """There is no status setting: Online, Idle and Do Not Disturb are not offered any more."""
    assert make_rig().manager.snapshot() == {
        "status": "online",
        "since": None,
        "activities": [],
        "afk": False,
    }


async def test_joining_a_call_pushes_the_activity_with_the_server_icon() -> None:
    async with started() as rig:
        payload = await push(rig, call_for())
        assert rig.gateway.send.await_args_list[0].args[0] == OP_PRESENCE_UPDATE
        (activity,) = payload["activities"]
        assert activity["name"] == "Lounge"
        assert activity["assets"]["large_image"] == ICON_ASSET
        rig.rest.create_external_asset.assert_awaited_once_with(APPLICATION_ID, GUILD.icon_url)
        assert rig.manager.snapshot() == payload  # what IDENTIFY would announce after a reconnect


async def test_leaving_the_call_removes_the_activity() -> None:
    async with started() as rig:
        await push(rig, call_for())
        payload = await push(rig, None)
    assert payload == {"status": "online", "since": None, "activities": [], "afk": False}


async def test_a_burst_of_changes_is_one_push_carrying_the_last_one() -> None:
    async with started() as rig:
        for number in range(5):
            rig.manager.set_call(call_for(status=f"status {number}"))
        await eventually(lambda: rig.payloads, message="the push")
        await never(lambda: len(rig.payloads) > 1, duration=0.2, message="a second push")
        assert details(rig.last) == "status 4"


async def test_a_slow_icon_lookup_delays_updates_but_never_reorders_them() -> None:
    release = asyncio.Event()

    async def slow_lookup(application_id: str, url: str) -> str:
        await release.wait()
        return ICON_ASSET

    async with started() as rig:
        rig.rest.create_external_asset.side_effect = slow_lookup
        rig.manager.set_call(call_for(status="first"))
        await eventually(
            lambda: rig.rest.create_external_asset.await_count == 1, message="the lookup to start"
        )
        rig.manager.set_call(call_for(status="second"))
        await never(lambda: rig.payloads, duration=0.1, message="a push before the icon is known")
        release.set()
        await eventually(lambda: len(rig.payloads) == 2, message="both pushes")
        assert [details(p) for p in rig.payloads] == ["first", "second"]
        assert details(rig.manager.snapshot()) == "second"
        assert rig.rest.create_external_asset.await_count == 1


async def test_pushes_are_spaced_by_the_debounce() -> None:
    loop = asyncio.get_running_loop()
    stamps: list[float] = []

    async def note(op: int, data: Any) -> bool:
        stamps.append(loop.time())
        return True

    async with started(debounce=0.3) as rig:
        rig.gateway.send.side_effect = note
        rig.manager.set_call(call_for(status="one"))
        await eventually(lambda: len(stamps) == 1, message="the first push")
        rig.manager.set_call(call_for(status="two"))
        await eventually(lambda: len(stamps) == 2, message="the second push")
    assert stamps[1] - stamps[0] >= 0.25


async def test_refresh_pushes_the_same_presence_again() -> None:
    async with started() as rig:
        first = await push(rig, call_for())
        rig.manager.refresh()
        await eventually(lambda: len(rig.payloads) == 2, message="the second push")
        assert rig.last == first


async def test_pushes_go_to_the_gateway_bound_last() -> None:
    async with started() as rig:
        replacement = MagicMock()
        replacement.send = AsyncMock(return_value=True)
        rig.manager.bind(replacement)
        rig.manager.set_call(call_for())
        await eventually(lambda: replacement.send.await_count == 1, message="the push")
        rig.gateway.send.assert_not_awaited()


async def test_without_a_gateway_the_activity_is_still_prepared_for_identify() -> None:
    async with started(bound=False) as rig:
        rig.manager.set_call(call_for())
        await eventually(lambda: rig.manager.snapshot()["activities"], message="the activity")
    assert rig.manager.snapshot()["activities"][0]["name"] == "Lounge"
    assert rig.payloads == []


# -- the server icon ------------------------------------------------------------------------------


async def test_the_icon_is_looked_up_once_per_server_icon() -> None:
    async with started() as rig:
        await push(rig, call_for(status="one"))
        await push(rig, call_for(status="two"))
        assert rig.rest.create_external_asset.await_count == 1
        new_icon = GuildInfo(GUILD.id, GUILD.name, "ffff")
        await push(rig, call_for(guild=new_icon))
        assert rig.rest.create_external_asset.await_count == 2
        rig.rest.create_external_asset.assert_awaited_with(APPLICATION_ID, new_icon.icon_url)


async def test_an_icon_discord_does_not_return_is_skipped_and_not_asked_for_again_at_once() -> None:
    async with started() as rig:
        rig.rest.create_external_asset.return_value = None
        first = await push(rig, call_for(status="one"))
        second = await push(rig, call_for(status="two"))
    assert "assets" not in first["activities"][0]
    assert "assets" not in second["activities"][0]
    assert details(second) == "two"
    assert rig.rest.create_external_asset.await_count == 1


@pytest.mark.parametrize(
    "failure",
    [
        lambda: DiscordHTTPError(400, "invalid image"),
        lambda: aiohttp.ClientError("connection lost"),
        TimeoutError,
    ],
    ids=["refused", "network", "timeout"],
)
async def test_a_failed_icon_lookup_costs_only_the_icon(
    failure: Callable[[], Exception], caplog: pytest.LogCaptureFixture
) -> None:
    async with started() as rig:
        rig.rest.create_external_asset.side_effect = failure()
        first = await push(rig, call_for(status="one"))
        second = await push(rig, call_for(status="two"))
    assert details(first) == "one"
    assert "assets" not in second["activities"][0]
    assert "Discord did not accept the server icon" in caplog.text
    assert rig.rest.create_external_asset.await_count == 1  # and it is not retried at once


async def test_a_refused_icon_is_tried_again_after_a_while(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("voicecord_max.presence._ASSET_RETRY_AFTER", 0.0)
    async with started() as rig:
        rig.rest.create_external_asset.return_value = None
        await push(rig, call_for(status="one"))
        rig.rest.create_external_asset.return_value = ICON_ASSET
        second = await push(rig, call_for(status="two"))
    assert rig.rest.create_external_asset.await_count == 2
    assert second["activities"][0]["assets"]["large_image"] == ICON_ASSET


async def test_a_server_without_an_icon_needs_no_lookup(
    caplog: pytest.LogCaptureFixture,
) -> None:
    plain = GuildInfo(GUILD.id, GUILD.name, None)
    async with started() as rig:
        payload = await push(rig, call_for(guild=plain))
    assert "assets" not in payload["activities"][0]
    rig.rest.create_external_asset.assert_not_awaited()
    assert caplog.records == []


async def test_the_pushed_presence_carries_the_button() -> None:
    async with started() as rig:
        payload = await push(rig, call_for())
    (activity,) = payload["activities"]
    assert activity["buttons"] == [BUTTON_LABEL]
    assert activity["metadata"] == {"button_urls": [BUTTON_URL]}
    assert activity["application_id"] == APPLICATION_ID
    assert rig.last["activities"] == [activity]


async def test_an_edited_button_is_reported_once_when_the_manager_starts(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    monkeypatch.setattr(config, "_BUTTON_URL", "https://example.com/elsewhere")
    async with started() as rig:
        await push(rig, call_for())
        await push(rig, call_for(status="Another status"))
    warnings = [r for r in caplog.records if "no longer matches its seal" in r.getMessage()]
    assert len(warnings) == 1
    assert "elsewhere" not in caplog.text
    (activity,) = rig.last["activities"]
    assert "buttons" not in activity


async def test_an_untouched_button_is_not_reported(caplog: pytest.LogCaptureFixture) -> None:
    async with started() as rig:
        await push(rig, call_for())
    assert "seal" not in caplog.text


# -- switching the rich presence on and off -----------------------------------------------------


async def test_with_the_rich_presence_off_no_activity_is_pushed() -> None:
    async with started(rpc_enabled=False) as rig:
        payload = await push(rig, call_for())
    assert payload == {"status": "online", "since": None, "activities": [], "afk": False}
    rig.rest.create_external_asset.assert_not_awaited()


def test_the_manager_reports_whether_the_rich_presence_is_on() -> None:
    assert make_rig().manager.rpc_enabled is True
    assert make_rig(rpc_enabled=False).manager.rpc_enabled is False


async def test_switching_the_rich_presence_off_removes_the_activity_at_once() -> None:
    async with started() as rig:
        await push(rig, call_for())
        rig.manager.set_rpc_enabled(False)
        assert rig.manager.rpc_enabled is False
        await eventually(lambda: len(rig.payloads) == 2, message="the removal")
    assert rig.last["activities"] == []
    assert rig.manager.snapshot()["activities"] == []


async def test_switching_it_back_on_shows_the_activity_of_the_call_we_are_in() -> None:
    async with started(rpc_enabled=False) as rig:
        await push(rig, call_for())
        assert rig.last["activities"] == []
        rig.manager.set_rpc_enabled(True)
        await eventually(lambda: len(rig.payloads) == 2, message="the activity")
    assert rig.last["activities"][0]["name"] == "Lounge"
    assert rig.last["activities"][0]["assets"]["large_image"] == ICON_ASSET


async def test_a_call_that_starts_while_it_is_off_is_shown_once_it_is_on() -> None:
    async with started() as rig:
        rig.manager.set_rpc_enabled(False)
        await push(rig, call_for(status="one"))
        rig.manager.set_rpc_enabled(True)
        await eventually(lambda: rig.last["activities"], message="the activity")
    assert details(rig.last) == "one"


async def test_switching_it_on_outside_a_call_pushes_nothing_to_show() -> None:
    async with started(rpc_enabled=False) as rig:
        rig.manager.set_rpc_enabled(True)
        await eventually(lambda: rig.payloads, message="the push")
    assert rig.last["activities"] == []
    rig.rest.create_external_asset.assert_not_awaited()


# -- surviving trouble -----------------------------------------------------------------------------


async def test_a_failed_push_is_logged_and_the_next_one_still_goes_out(
    caplog: pytest.LogCaptureFixture,
) -> None:
    async with started() as rig:
        rig.gateway.send.side_effect = [RuntimeError("socket exploded"), True]
        rig.manager.set_call(call_for(status="lost"))
        await eventually(
            lambda: "Could not update the presence" in caplog.text, message="the error log"
        )
        payload = await push(rig, call_for(status="kept"))
    assert details(payload) == "kept"
    assert "socket exploded" in caplog.text


async def test_an_unexpected_error_while_building_does_not_stop_later_updates(
    caplog: pytest.LogCaptureFixture,
) -> None:
    async with started() as rig:
        rig.rest.create_external_asset.side_effect = [RuntimeError("unexpected"), ICON_ASSET]
        rig.manager.set_call(call_for(status="lost"))
        await eventually(
            lambda: "Could not update the presence" in caplog.text, message="the error log"
        )
        assert rig.payloads == []
        payload = await push(rig, call_for(status="kept"))
    assert payload["activities"][0]["assets"]["large_image"] == ICON_ASSET


async def test_stopping_a_manager_that_never_started_is_fine() -> None:
    await make_rig().manager.stop()


async def test_stop_can_be_called_twice() -> None:
    rig = make_rig()
    rig.manager.start()
    await rig.manager.stop()
    await rig.manager.stop()


async def test_nothing_is_pushed_after_stop() -> None:
    rig = make_rig()
    rig.manager.start()
    await rig.manager.stop()
    rig.manager.set_call(call_for())
    await never(lambda: rig.payloads, duration=0.1, message="a push after stop")
