"""Optional Tier 1 BYOK abstract base classes decoupled from the $0 core."""

from __future__ import annotations

from abc import ABC, abstractmethod
from collections.abc import Sequence
from datetime import date, datetime

from pydantic import BaseModel, Field


class KeywordVolumeResult(BaseModel):
    """Normalized monthly search volume record from an optional BYOK provider."""

    keyword: str
    monthly_volume: int | None = None
    cpc: float | None = None
    competition: float | None = None
    provider: str
    fetched_at: datetime | None = None


class SerpResultItem(BaseModel):
    """Minimal organic SERP placement metadata for Weak-SERP scoring."""

    position: int = Field(ge=1)
    url: str
    domain: str
    title: str
    published_date: date | None = None
    word_count: int | None = None


class SerpSnapshot(BaseModel):
    """Top-10 SERP, PAA, and AI Overview snapshot returned by a SerpProvider."""

    query: str
    provider: str
    organic_results: list[SerpResultItem] = Field(default_factory=list)
    paa_questions: list[str] = Field(default_factory=list)
    has_ai_overview: bool = False
    ai_overview_cited_domains: list[str] = Field(default_factory=list)


class VolumeProvider(ABC):
    """Abstract base class for optional paid keyword volume providers (e.g., DataForSEO)."""

    @property
    @abstractmethod
    def provider_name(self) -> str:
        """Return canonical provider identifier."""

    @abstractmethod
    async def fetch_volumes(
        self,
        keywords: Sequence[str],
        *,
        location_code: int = 2840,
        language_code: str = "en",
    ) -> list[KeywordVolumeResult]:
        """Fetch monthly search volume metrics for a batch of keywords."""


class SerpProvider(ABC):
    """Abstract base class for optional paid SERP / PAA / AIO providers."""

    @property
    @abstractmethod
    def provider_name(self) -> str:
        """Return canonical provider identifier."""

    @abstractmethod
    async def fetch_serp(
        self,
        query: str,
        *,
        location_code: int = 2840,
        language_code: str = "en",
        include_ai_overview: bool = False,
    ) -> SerpSnapshot:
        """Fetch top-10 organic results, PAA questions, and optional AIO citations."""
