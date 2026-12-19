"""Shared pytest fixtures for WildeWire tests."""

from __future__ import annotations

from collections.abc import AsyncIterator
from pathlib import Path

import pytest_asyncio

from wildewire.storage.db import RadarDB


@pytest_asyncio.fixture
async def radar_db(tmp_path: Path) -> AsyncIterator[RadarDB]:
    """Yield an initialized RadarDB instance backed by a temporary file."""
    db_path = tmp_path / "radar.db"
    async with RadarDB(db_path) as db:
        yield db
