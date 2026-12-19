"""Shared domain models and enumerations for WildeWire."""

from __future__ import annotations

from datetime import datetime
from enum import StrEnum

from pydantic import BaseModel, Field


class SourceEngine(StrEnum):
    """Supported Tier 0 signal sources."""

    GOOGLE_WEB = "google_web"
    GOOGLE_YT = "google_yt"
    BING = "bing"
    TRENDS_RSS = "trends_rss"
    WIKIMEDIA = "wikimedia"
    HN_ALGOLIA = "hn_algolia"


class IntentBucket(StrEnum):
    """Editorial intent taxonomy for local LLM triage."""

    BUYER_REGRET_FRICTION = "buyer_regret_friction"
    UNANSWERED_HOW_TO = "unanswered_how_to"
    SWITCHING_COMPARISON = "switching_comparison"
    EMERGING_STORY_SPIKE = "emerging_story_spike"
    COMMODITY_DEFINITION = "commodity_definition"


class IncomingQuery(BaseModel):
    """Normalized-ready query observation emitted by a collector."""

    raw_phrase: str
    source_engine: SourceEngine
    relevance_score: int | None = None
    rank_position: int | None = None
    seed_query: str | None = None
    modifier: str | None = None
    reference_url: str | None = None
    observed_at: datetime | None = None


class StoredQuery(BaseModel):
    """Persisted row from the `queries` table."""

    id: int
    normalized_phrase: str
    display_phrase: str
    canonical_id: int | None = None
    dedup_similarity: float | None = None
    source_engine: str
    relevance_score: int | None = None
    best_rank: int | None = None
    cross_engine_count: int
    observation_count: int
    first_seen_at: str
    last_seen_at: str


class TrendSnapshot(BaseModel):
    """Time-series velocity datapoint for Trends RSS or Wikimedia AQS."""

    source: str
    entity_key: str
    geo: str = "US"
    bucket_date: str
    metric_value: int
    metric_label: str | None = None
    reference_url: str | None = None
    query_id: int | None = None
    captured_at: datetime | None = None


class IntentClassification(BaseModel):
    """Editorial intent classification produced by local Qwen3 triage."""

    query_id: int
    canonical_topic: str
    intent_bucket: IntentBucket
    angle_score: int = Field(ge=1, le=5)
    rationale: str
    model_name: str
    prompt_version: str = "v1"
    classified_at: datetime | None = None


class DedupMatch(BaseModel):
    """Single near-duplicate merge decision."""

    duplicate_id: int
    canonical_id: int
    similarity: float


class DedupReport(BaseModel):
    """Summary of a hybrid deduplication pass."""

    scanned: int
    merged: int
    canonical_count: int
    merges: list[DedupMatch] = Field(default_factory=list)
