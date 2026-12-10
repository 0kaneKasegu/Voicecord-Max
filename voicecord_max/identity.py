"""Where this client connects and how it introduces itself (identical for REST and Gateway)."""

from __future__ import annotations

API_VERSION = 9

#: Discord's own addresses. They are fixed on purpose, so the account token is only ever sent
#: to Discord; there is no setting that points the program anywhere else.
API_BASE = f"https://discord.com/api/v{API_VERSION}"
GATEWAY_URL = "wss://gateway.discord.gg"

USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)

GATEWAY_PROPERTIES = {"os": "Windows", "browser": "Chrome", "device": ""}
