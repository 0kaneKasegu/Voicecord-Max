"""How this client introduces itself to Discord (kept identical for REST and Gateway)."""

from __future__ import annotations

API_VERSION = 9

USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)

GATEWAY_PROPERTIES = {"os": "Windows", "browser": "Chrome", "device": ""}
