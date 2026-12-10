from __future__ import annotations

import logging
from collections.abc import Iterator

import pytest


@pytest.fixture(autouse=True)
def _package_logging() -> Iterator[None]:
    """Let the package's INFO messages through, as the real entry point does."""
    package = logging.getLogger("voicecord_max")
    previous = package.level
    package.setLevel(logging.INFO)
    yield
    package.setLevel(previous)
