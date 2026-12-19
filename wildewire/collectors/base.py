"""Shared base classes and persistence helpers for Tier 0 collectors."""

from __future__ import annotations

from abc import ABC

from pydantic import BaseModel, Field

from wildewire.models import IncomingQuery, SourceEngine, TrendSnapshot
from wildewire.net.client import PoliteHttpClient
from wildewire.storage.db import RadarDB


class CollectorResult(BaseModel):
    """Structured output returned by any Tier 0 collector."""

    source_engine: SourceEngine
    queries: list[IncomingQuery] = Field(default_factory=list)
    snapshots: list[TrendSnapshot] = Field(default_factory=list)
    requests_made: int = 0
    cache_hits: int = 0
    warnings: list[str] = Field(default_factory=list)


class BaseCollector(ABC):
    """Base class for Tier 0 collectors backed by PoliteHttpClient."""

    def __init__(self, http: PoliteHttpClient) -> None:
        self.http = http


async def persist_collector_result(
    db: RadarDB, result: CollectorResult
) -> tuple[int, int]:
    """Persist a collector's queries and trend snapshots into RadarDB."""
    persisted_queries = 0
    if result.queries:
        stored = await db.upsert_queries(result.queries)
        persisted_queries = len(stored)

    persisted_snapshots = 0
    for snapshot in result.snapshots:
        await db.upsert_trend_snapshot(snapshot)
        persisted_snapshots += 1

    return persisted_queries, persisted_snapshots
