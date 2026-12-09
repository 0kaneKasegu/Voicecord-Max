"""Status and rich presence ("RPC"): server icon, channel name, channel status, call timer."""

from __future__ import annotations

import asyncio
import contextlib
import logging
from typing import TYPE_CHECKING, Any

from .config import RpcSettings, Status
from .gateway import OP_PRESENCE_UPDATE
from .models import CallInfo, GuildInfo
from .rest import REST_ERRORS, DiscordREST
from .utils import truncate

if TYPE_CHECKING:
    from .gateway import GatewayClient

log = logging.getLogger(__name__)

_FIELD_LIMIT = 128  # Discord truncates activity text beyond this
_ASSET_RETRY_AFTER = 600.0  # seconds before retrying an icon Discord refused


def _clip(text: str) -> str:
    """One line, at most 128 characters; Discord ignores fields shorter than two."""
    text = truncate(" ".join(text.split()), _FIELD_LIMIT)
    return text if len(text) >= 2 else ""


def _render(template: str, call: CallInfo) -> str:
    return _clip(
        template.format(
            channel=call.channel.name,
            guild=call.guild.name,
            status=call.status or "",
            kind=call.channel.kind,
        )
    )


def build_activity(call: CallInfo, rpc: RpcSettings, *, large_image: str | None) -> dict[str, Any]:
    """The activity shown on the profile while we are in *call*.

    * title      - the channel name
    * details    - the voice channel status (the stage topic on stage channels)
    * state      - the server name
    * large image - the server icon (needs an application ID, see README)
    * timestamp  - when the call started; Discord shows it as elapsed time
    * button     - a link under the activity (also needs the application ID)
    """
    activity: dict[str, Any] = {
        "type": int(rpc.activity_type),
        "name": _render(rpc.name, call) or call.channel.name,
        "details": _render(rpc.details, call) or f"In a {call.channel.kind}",
        "timestamps": {"start": call.started_at_ms},
    }
    if state := _render(rpc.state, call):
        activity["state"] = state
    if rpc.application_id:
        activity["application_id"] = rpc.application_id
        if rpc.button_url:
            # A user session sends the labels in "buttons" and the links next to them in metadata.
            activity["buttons"] = [rpc.button_label]
            activity["metadata"] = {"button_urls": [rpc.button_url]}
    if large_image:
        activity["assets"] = {"large_image": large_image, "large_text": _clip(call.guild.name)}
    return activity


class PresenceManager:
    """Owns the online status and the activity, and pushes changes to the gateway.

    Updates are coalesced by a single worker so the last change always wins and image lookups
    can never reorder them.
    """

    def __init__(
        self,
        *,
        rest: DiscordREST,
        rpc: RpcSettings,
        status: Status,
        afk: bool,
        debounce: float = 0.25,
    ) -> None:
        self._rest = rest
        self._rpc = rpc
        self.status = status
        self._afk = afk
        self._debounce = debounce
        self._gateway: GatewayClient | None = None
        self._call: CallInfo | None = None
        self._activity: dict[str, Any] | None = None
        self._dirty = asyncio.Event()
        self._task: asyncio.Task[None] | None = None
        self._assets: dict[str, str] = {}
        self._asset_failed_at: dict[str, float] = {}
        self._warned_no_application = False

    def bind(self, gateway: GatewayClient) -> None:
        self._gateway = gateway

    def start(self) -> None:
        self._task = asyncio.create_task(self._worker(), name="presence")

    async def stop(self) -> None:
        if self._task is not None:
            self._task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._task

    def snapshot(self) -> dict[str, Any]:
        """The presence to announce on IDENTIFY and on every update."""
        return {
            "status": self.status.value,
            "since": None,
            "activities": [self._activity] if self._activity else [],
            "afk": self._afk,
        }

    def set_call(self, call: CallInfo | None) -> None:
        self._call = call
        self._dirty.set()

    def set_status(self, status: Status) -> None:
        self.status = status
        self._dirty.set()

    def refresh(self) -> None:
        """Push the current presence again (after a reconnect, for example)."""
        self._dirty.set()

    async def _worker(self) -> None:
        while True:
            await self._dirty.wait()
            self._dirty.clear()
            try:
                self._activity = await self._build(self._call)
                if self._gateway is not None:
                    await self._gateway.send(OP_PRESENCE_UPDATE, self.snapshot())
            except Exception:
                log.exception("Could not update the presence")
            await asyncio.sleep(self._debounce)

    async def _build(self, call: CallInfo | None) -> dict[str, Any] | None:
        if call is None or not self._rpc.enabled:
            return None
        self._explain_missing_application(call.guild)
        return build_activity(call, self._rpc, large_image=await self._icon_asset(call.guild))

    def _explain_missing_application(self, guild: GuildInfo) -> None:
        """Say once what the rich presence lacks because there is no application ID."""
        if self._rpc.application_id or self._warned_no_application:
            return
        missing = []
        if guild.icon_url is not None:
            missing.append("server icon")
        if self._rpc.button_url:
            missing.append("button")
        if missing:
            self._warned_no_application = True
            log.warning(
                "RPC_APPLICATION_ID is not set, so the rich presence has no %s. "
                "Create an application at discord.com/developers/applications and set its ID.",
                " and no ".join(missing),
            )

    async def _icon_asset(self, guild: GuildInfo) -> str | None:
        url = guild.icon_url
        if url is None or not self._rpc.application_id:
            return None
        if (cached := self._assets.get(url)) is not None:
            return cached
        now = asyncio.get_running_loop().time()
        failed_at = self._asset_failed_at.get(url)
        if failed_at is not None and now - failed_at < _ASSET_RETRY_AFTER:
            return None
        try:
            asset = await self._rest.create_external_asset(self._rpc.application_id, url)
        except REST_ERRORS as exc:
            log.warning("Discord did not accept the server icon for the presence: %s", exc)
            asset = None
        if asset is None:
            self._asset_failed_at[url] = now
            return None
        self._assets[url] = asset
        return asset
