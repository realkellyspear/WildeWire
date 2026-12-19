"""Bing autocomplete collector using api.bing.com/qsonhs.aspx."""

from __future__ import annotations

from collections.abc import Sequence
from datetime import datetime
from typing import Any

from wildewire.collectors.base import BaseCollector, CollectorResult
from wildewire.collectors.modifiers import expand_seed_queries
from wildewire.models import IncomingQuery, SourceEngine
from wildewire.net.circuit_breaker import CircuitBreakerOpenError
from wildewire.net.client import PoliteHttpClient, PoliteHttpError

BING_SUGGEST_URL = "https://api.bing.com/qsonhs.aspx"


def parse_bing_suggest(
    payload: Any,
    *,
    seed_query: str,
    modifier: str | None,
    observed_at: datetime | None = None,
) -> list[IncomingQuery]:
    """Parse Bing qsonhs.aspx JSON and handle FullResults == 0 gracefully."""
    if not isinstance(payload, dict):
        return []
    as_block = payload.get("AS")
    if not isinstance(as_block, dict):
        return []
    if as_block.get("FullResults") == 0:
        return []
    groups = as_block.get("Results")
    if not isinstance(groups, list):
        return []

    results: list[IncomingQuery] = []
    rank = 0
    for group in groups:
        if not isinstance(group, dict):
            continue
        suggests = group.get("Suggests")
        if not isinstance(suggests, list):
            continue
        for item in suggests:
            if not isinstance(item, dict):
                continue
            raw_txt = item.get("Txt")
            if not isinstance(raw_txt, str):
                continue
            phrase = " ".join(raw_txt.split())
            if not phrase:
                continue
            rank += 1
            results.append(
                IncomingQuery(
                    raw_phrase=phrase,
                    source_engine=SourceEngine.BING,
                    relevance_score=None,
                    rank_position=rank,
                    seed_query=seed_query,
                    modifier=modifier,
                    observed_at=observed_at,
                )
            )
    return results


class BingSuggestCollector(BaseCollector):
    """Harvest Bing autocomplete phrases with pinned market localization."""

    def __init__(self, http: PoliteHttpClient, *, mkt: str = "en-US") -> None:
        super().__init__(http)
        self.mkt = mkt

    async def fetch_one(
        self,
        query: str,
        *,
        seed_query: str | None = None,
        modifier: str | None = None,
    ) -> tuple[list[IncomingQuery], bool]:
        """Fetch and parse a single Bing autocomplete probe."""
        resp = await self.http.get(
            BING_SUGGEST_URL,
            params={"mkt": self.mkt, "q": query},
            source_type="autocomplete",
            expect_json=True,
        )
        parsed = parse_bing_suggest(
            resp.json(),
            seed_query=seed_query or query,
            modifier=modifier,
        )
        return parsed, resp.from_cache

    async def collect(
        self,
        seed: str,
        *,
        expand_alphabet: bool = True,
        expand_editorial: bool = True,
        custom_modifiers: Sequence[str] | None = None,
    ) -> CollectorResult:
        """Run recursive seed + modifier expansion against Bing qsonhs.aspx."""
        probes = expand_seed_queries(
            seed,
            include_alphabet=expand_alphabet,
            include_editorial=expand_editorial,
            custom_modifiers=custom_modifiers,
        )

        result = CollectorResult(source_engine=SourceEngine.BING)
        for probe_query, modifier in probes:
            try:
                items, from_cache = await self.fetch_one(
                    probe_query,
                    seed_query=seed,
                    modifier=modifier,
                )
            except CircuitBreakerOpenError as exc:
                result.warnings.append(str(exc))
                break
            except PoliteHttpError as exc:
                result.warnings.append(str(exc))
                continue

            if from_cache:
                result.cache_hits += 1
            else:
                result.requests_made += 1
            result.queries.extend(items)

        return result
