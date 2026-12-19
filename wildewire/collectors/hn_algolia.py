"""Hacker News Algolia API collector (titles, scores, timestamps, URLs only)."""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any, Literal

from wildewire.collectors.base import BaseCollector, CollectorResult
from wildewire.models import IncomingQuery, SourceEngine
from wildewire.net.client import PoliteHttpClient
from wildewire.storage.ranking import compute_seed_relevance

HN_SEARCH_URL = "https://hn.algolia.com/api/v1/search"
HN_SEARCH_BY_DATE_URL = "https://hn.algolia.com/api/v1/search_by_date"


def _parse_created_at(hit: dict[str, Any]) -> datetime | None:
    raw_iso = hit.get("created_at")
    if isinstance(raw_iso, str) and raw_iso.strip():
        try:
            dt = datetime.fromisoformat(raw_iso.strip().replace("Z", "+00:00"))
            return dt.astimezone(timezone.utc) if dt.tzinfo else dt.replace(tzinfo=timezone.utc)
        except ValueError:
            pass
    raw_epoch = hit.get("created_at_i")
    if isinstance(raw_epoch, (int, float)) and not isinstance(raw_epoch, bool):
        return datetime.fromtimestamp(float(raw_epoch), tz=timezone.utc)
    return None


def parse_hn_hits(
    payload: Any,
    *,
    seed_query: str,
    filter_off_topic: bool = True,
) -> list[IncomingQuery]:
    """Extract on-topic story titles, integer points, timestamps, and item URLs with zero comment body or PII."""
    if not isinstance(payload, dict):
        return []
    hits = payload.get("hits")
    if not isinstance(hits, list):
        return []

    has_seed = bool(seed_query and seed_query.strip())
    by_story: dict[str, IncomingQuery] = {}
    order: list[str] = []

    for hit in hits:
        if not isinstance(hit, dict):
            continue

        raw_title = hit.get("title") or hit.get("story_title")
        if not isinstance(raw_title, str):
            continue
        title = " ".join(raw_title.split())
        if not title:
            continue

        if filter_off_topic and has_seed and not compute_seed_relevance(title, seed_query).is_on_topic:
            continue

        raw_story_id = hit.get("story_id") or hit.get("objectID")
        story_key = str(raw_story_id).strip() if raw_story_id is not None else ""
        ref_url = f"https://news.ycombinator.com/item?id={story_key}" if story_key else None

        raw_points = hit.get("points")
        points = (
            raw_points
            if isinstance(raw_points, int) and not isinstance(raw_points, bool)
            else None
        )
        observed_at = _parse_created_at(hit)

        dedup_key = story_key or f"title:{title.lower()}"
        if dedup_key not in by_story:
            rank = len(order) + 1
            order.append(dedup_key)
            by_story[dedup_key] = IncomingQuery(
                raw_phrase=title,
                source_engine=SourceEngine.HN_ALGOLIA,
                relevance_score=points,
                rank_position=rank,
                seed_query=seed_query,
                reference_url=ref_url,
                observed_at=observed_at,
            )
        else:
            existing = by_story[dedup_key]
            if points is not None and (
                existing.relevance_score is None or points > existing.relevance_score
            ):
                existing.relevance_score = points

    return [by_story[k] for k in order]


class HnAlgoliaCollector(BaseCollector):
    """Harvest ask_hn and story pain-point titles from HN Algolia."""

    async def collect(
        self,
        query: str,
        *,
        mode: Literal["relevance", "recent"] = "relevance",
        tags: str = "(story,ask_hn)",
        hits_per_page: int = 50,
        restrict_to_title: bool = True,
        filter_off_topic: bool = True,
    ) -> CollectorResult:
        """Query HN Algolia search or search_by_date and return minimized IncomingQuery rows."""
        url = HN_SEARCH_BY_DATE_URL if mode == "recent" else HN_SEARCH_URL
        clamped_hits = max(1, min(1000, int(hits_per_page)))
        params: dict[str, Any] = {
            "query": query,
            "tags": tags,
            "hitsPerPage": clamped_hits,
        }
        if restrict_to_title:
            params["restrictSearchableAttributes"] = "title"

        resp = await self.http.get(
            url,
            params=params,
            source_type="hn_algolia",
            expect_json=True,
        )
        queries = parse_hn_hits(
            resp.json(),
            seed_query=query,
            filter_off_topic=filter_off_topic,
        )
        return CollectorResult(
            source_engine=SourceEngine.HN_ALGOLIA,
            queries=queries,
            requests_made=0 if resp.from_cache else 1,
            cache_hits=1 if resp.from_cache else 0,
        )
