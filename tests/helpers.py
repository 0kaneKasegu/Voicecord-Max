"""Shared helpers for the tests."""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from typing import Any


async def eventually(
    check: Callable[[], Any], *, limit: float = 5.0, message: str = "the condition"
) -> Any:
    """Poll *check* until it returns something truthy, and return that."""
    loop = asyncio.get_running_loop()
    deadline = loop.time() + limit
    while True:
        result = check()
        if result:
            return result
        if loop.time() >= deadline:
            raise AssertionError(f"timed out waiting for {message}")
        await asyncio.sleep(0.01)


async def never(check: Callable[[], Any], *, duration: float = 0.5, message: str = "") -> None:
    """Assert that *check* stays falsy for *duration* seconds."""
    loop = asyncio.get_running_loop()
    deadline = loop.time() + duration
    while loop.time() < deadline:
        if check():
            raise AssertionError(f"unexpected: {message or 'the condition became true'}")
        await asyncio.sleep(0.01)
