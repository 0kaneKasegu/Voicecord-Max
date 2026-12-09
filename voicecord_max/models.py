"""Plain data objects describing the server, channel and call we are in."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

CHANNEL_TYPE_VOICE = 2
CHANNEL_TYPE_STAGE = 13
VOICE_CHANNEL_TYPES = frozenset({CHANNEL_TYPE_VOICE, CHANNEL_TYPE_STAGE})


@dataclass(frozen=True, slots=True)
class GuildInfo:
    id: str
    name: str
    icon: str | None = None

    @classmethod
    def from_api(cls, data: Mapping[str, Any]) -> GuildInfo:
        return cls(
            id=str(data["id"]),
            name=str(data.get("name") or "Unknown server"),
            icon=data.get("icon") or None,
        )

    @property
    def icon_url(self) -> str | None:
        """Static PNG of the server icon, or ``None`` if the server has no icon."""
        if not self.icon:
            return None
        return f"https://cdn.discordapp.com/icons/{self.id}/{self.icon}.png?size=512"


@dataclass(frozen=True, slots=True)
class ChannelInfo:
    id: str
    guild_id: str
    name: str
    type: int

    @classmethod
    def from_api(cls, data: Mapping[str, Any]) -> ChannelInfo:
        return cls(
            id=str(data["id"]),
            guild_id=str(data.get("guild_id") or ""),
            name=str(data.get("name") or "Unknown channel"),
            type=int(data.get("type", -1)),
        )

    @property
    def is_stage(self) -> bool:
        return self.type == CHANNEL_TYPE_STAGE

    @property
    def kind(self) -> str:
        return "stage channel" if self.is_stage else "voice channel"


@dataclass(frozen=True, slots=True)
class CallInfo:
    """Everything the rich presence needs to describe the call we are in."""

    guild: GuildInfo
    channel: ChannelInfo
    status: str | None  # voice channel status, or the stage topic for stage channels
    started_at: float  # unix seconds; the presence timer counts up from here

    @property
    def started_at_ms(self) -> int:
        return int(self.started_at * 1000)
