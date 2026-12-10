"""Sample credentials for the tests.

They are put together when the tests start instead of being written out, so that no text shaped
like a Discord token or a webhook link sits in the source as plain text. None of them was ever
valid.
"""

from __future__ import annotations


def _token(user: str, stamp: str, tail: str) -> str:
    return ".".join([user, stamp, tail])


def webhook_url(webhook_id: str, secret: str) -> str:
    return "/".join(["https:", "", "discord.com", "api", "webhooks", webhook_id, secret])


# Shaped like real tokens on purpose, so that the redaction safety net is exercised too.
TOKEN = _token("MTAwMDAwMDAwMDAwMDAwMDAx", "GabcDE", "abcdefghijklmnopqrstuvwxyz0123456789")
SECOND_TOKEN = _token("MTAwMDAwMDAwMDAwMDAwMDAy", "GzzzZZ", "z" * 36)
THIRD_TOKEN = _token("MTAwMDAwMDAwMDAwMDAwMDAz", "GqqqQQ", "q" * 36)

WEBHOOK_SECRET = "whsecret_ABCDEFGHIJKLMNOPQRSTUVWXYZ-0123456789"
WEBHOOK = webhook_url("123456789012345678", "abcDEF-ghi_JKL")
OTHER_WEBHOOK = webhook_url("223456789012345678", "zyxWVU-tsr_QPO")
