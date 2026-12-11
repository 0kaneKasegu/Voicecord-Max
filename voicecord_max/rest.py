"""Minimal Discord REST client: just the endpoints this project needs."""

from __future__ import annotations

import asyncio
import logging
import re
import time
from typing import Any

import aiohttp

from . import identity
from .config import Secret

log = logging.getLogger(__name__)

_MAX_RATE_LIMIT_WAIT = 60.0
_ID_IN_PATH = re.compile(r"\d{15,21}")  # snowflakes: channels, servers, applications, messages
_DISCORD_EPOCH_MS = 1420070400000


class DiscordHTTPError(Exception):
    """Discord answered with an error status."""

    def __init__(self, status: int, message: str, code: int | None = None) -> None:
        suffix = f" (code {code})" if code else ""
        super().__init__(f"HTTP {status}: {message}{suffix}")
        self.status = status
        self.message = message
        self.code = code


class Unauthorized(DiscordHTTPError):
    """401: the token is wrong or was revoked."""


class Forbidden(DiscordHTTPError):
    """403: the account is not allowed to do this."""


class NotFound(DiscordHTTPError):
    """404: no such channel / server / message (or it is not visible to the account)."""


#: Everything a REST call can raise; handy for ``except REST_ERRORS``.
REST_ERRORS = (DiscordHTTPError, aiohttp.ClientError, TimeoutError)


class DiscordREST:
    def __init__(
        self,
        session: aiohttp.ClientSession,
        token: Secret,
        *,
        retries: int = 3,
        timeout: float = 20.0,
    ) -> None:
        self._session = session
        self._base = identity.API_BASE
        self._retries = retries
        self._timeout = aiohttp.ClientTimeout(total=timeout)
        self._headers = {"Authorization": token.reveal(), "User-Agent": identity.USER_AGENT}

    async def request(
        self, method: str, path: str, *, json: Any = None, wait_on_rate_limit: bool = True
    ) -> Any:
        """Call the API; retries rate limits (429), server errors and network hiccups.

        With ``wait_on_rate_limit=False`` a 429 is raised at once instead of being waited out, for
        callers that would rather give up than make Discord ask twice.
        """
        url = f"{self._base}{path}"
        for attempt in range(self._retries + 1):
            last_attempt = attempt == self._retries
            try:
                async with self._session.request(
                    method, url, json=json, headers=self._headers, timeout=self._timeout
                ) as response:
                    status = response.status
                    if status == 429:
                        wait = await _retry_after(response)
                        if not wait_on_rate_limit or last_attempt or wait > _MAX_RATE_LIMIT_WAIT:
                            raise DiscordHTTPError(429, f"rate limited for {wait:.0f}s")
                        log.warning(
                            "Rate limited on %s %s; waiting %.1fs",
                            method,
                            _ID_IN_PATH.sub("{id}", path),  # IDs do not belong in a log line
                            wait,
                        )
                        await asyncio.sleep(wait + 0.1)
                        continue
                    body = await _read_body(response)
                    if 200 <= status < 300:
                        return body
                    if status >= 500 and not last_attempt:
                        await asyncio.sleep(2**attempt)
                        continue
                    raise _error_for(status, body)
            except (aiohttp.ClientError, TimeoutError):
                if last_attempt:
                    raise
                await asyncio.sleep(2**attempt)
        raise AssertionError("unreachable")

    # -- endpoints ---------------------------------------------------------------------------

    async def get_current_user(self) -> dict[str, Any]:
        return _as_dict(await self.request("GET", "/users/@me"))

    async def get_channel(self, channel_id: str) -> dict[str, Any]:
        return _as_dict(await self.request("GET", f"/channels/{channel_id}"))

    async def get_guild(self, guild_id: str) -> dict[str, Any]:
        return _as_dict(await self.request("GET", f"/guilds/{guild_id}"))

    async def get_guild_channels(self, guild_id: str) -> list[dict[str, Any]]:
        data = await self.request("GET", f"/guilds/{guild_id}/channels")
        return [item for item in data if isinstance(item, dict)] if isinstance(data, list) else []

    async def get_stage_instance(self, channel_id: str) -> dict[str, Any] | None:
        """The live stage in a stage channel, or ``None`` if nobody has started one."""
        try:
            return _as_dict(await self.request("GET", f"/stage-instances/{channel_id}"))
        except NotFound:
            return None

    async def create_external_asset(self, application_id: str, url: str) -> str | None:
        """Ask Discord to proxy an image so a rich presence can use it; returns ``mp:...``."""
        data = await self.request(
            "POST", f"/applications/{application_id}/external-assets", json={"urls": [url]}
        )
        if isinstance(data, list) and data and isinstance(data[0], dict):
            path = data[0].get("external_asset_path")
            if isinstance(path, str) and path:
                return f"mp:{path}"
        return None

    async def send_message(
        self,
        channel_id: str,
        content: str,
        *,
        reply_to: str | None = None,
        patient: bool = True,
    ) -> None:
        """Post a message that cannot ping anybody, optionally as a reply to *reply_to*.

        A message nobody is waiting for should not be sent again after a rate limit: with
        ``patient=False`` a 429 raises ``DiscordHTTPError`` at once.
        """
        body: dict[str, Any] = {
            "content": content,
            "allowed_mentions": {"parse": [], "replied_user": False},
            # Like the Discord apps, which send a snowflake-shaped nonce with every message.
            "nonce": str((int(time.time() * 1000) - _DISCORD_EPOCH_MS) << 22),
        }
        if reply_to is not None:
            body["message_reference"] = {"message_id": reply_to, "fail_if_not_exists": False}
        await self.request(
            "POST", f"/channels/{channel_id}/messages", json=body, wait_on_rate_limit=patient
        )

    async def trigger_typing(self, channel_id: str) -> None:
        """Show "typing..." in a chat for a few seconds, the way the Discord apps do."""
        await self.request("POST", f"/channels/{channel_id}/typing", wait_on_rate_limit=False)

    async def delete_message(self, channel_id: str, message_id: str) -> None:
        await self.request("DELETE", f"/channels/{channel_id}/messages/{message_id}")

    async def edit_message(self, channel_id: str, message_id: str, content: str) -> None:
        """Replace the text of one of our own messages, without notifying anybody."""
        await self.request(
            "PATCH",
            f"/channels/{channel_id}/messages/{message_id}",
            json={"content": content, "allowed_mentions": {"parse": []}},
        )


def _as_dict(data: Any) -> dict[str, Any]:
    if not isinstance(data, dict):
        raise DiscordHTTPError(502, "unexpected response from Discord")
    return data


async def _read_body(response: aiohttp.ClientResponse) -> Any:
    if response.status == 204:
        return None
    try:
        return await response.json(content_type=None)
    except (aiohttp.ClientError, ValueError):
        return None


async def _retry_after(response: aiohttp.ClientResponse) -> float:
    try:
        body = await response.json(content_type=None)
        return max(float(body["retry_after"]), 0.1)
    except (aiohttp.ClientError, ValueError, KeyError, TypeError):
        return max(float(response.headers.get("Retry-After", "1") or 1), 0.1)


def _error_for(status: int, body: Any) -> DiscordHTTPError:
    message = "request failed"
    code: int | None = None
    if isinstance(body, dict):
        message = str(body.get("message") or message)
        raw_code = body.get("code")
        code = raw_code if isinstance(raw_code, int) else None
    classes = {401: Unauthorized, 403: Forbidden, 404: NotFound}
    return classes.get(status, DiscordHTTPError)(status, message, code)
