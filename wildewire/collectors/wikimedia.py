"""Wikimedia Pageviews and Edits REST API collector (strictly agent=user)."""

from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
from typing import Any
from urllib.parse import quote

from wildewire.collectors.base import BaseCollector, CollectorResult
from wildewire.models import IncomingQuery, SourceEngine, TrendSnapshot
from wildewire.net.client import PoliteHttpClient

WIKIMEDIA_AQS_BASE = "https://wikimedia.org/api/rest_v1/metrics"
AGENT_USER = "user"


def _format_bucket_date(raw_ts: Any) -> str | None:
    if not isinstance(raw_ts, str):
        return None
    digits = "".join(ch for ch in raw_ts if ch.isdigit())
    if len(digits) < 8:
        return None
    return f"{digits[0:4]}-{digits[4:6]}-{digits[6:8]}"


def _extract_edit_records(payload: Any) -> list[tuple[str, int]]:
    if not isinstance(payload, dict):
        return []
    items = payload.get("items")
    if not isinstance(items, list):
        return []

    records: list[tuple[str, int]] = []
    for item in items:
        if not isinstance(item, dict):
            continue
        nested = item.get("results")
        entries = nested if isinstance(nested, list) else [item]
        for entry in entries:
            if not isinstance(entry, dict):
                continue
            bucket = _format_bucket_date(entry.get("timestamp"))
            raw_edits = entry.get("edits")
            if bucket is not None and isinstance(raw_edits, int) and not isinstance(raw_edits, bool):
                records.append((bucket, raw_edits))
    return records


class WikimediaCollector(BaseCollector):
    """Resolve Wikipedia slugs and pull daily agent=user pageview/edit trajectories."""

    def __init__(
        self,
        http: PoliteHttpClient,
        *,
        project: str = "en.wikipedia",
    ) -> None:
        super().__init__(http)
        self.project = project

    async def _resolve_slug_with_cache_flag(
        self, phrase: str
    ) -> tuple[tuple[str, str] | None, bool]:
        search_url = f"https://{self.project}.org/w/rest.php/v1/search/page"
        resp = await self.http.get(
            search_url,
            params={"q": phrase, "limit": 1},
            source_type="wikimedia",
            expect_json=True,
        )
        if resp.status_code == 404:
            return None, resp.from_cache

        payload = resp.json()
        pages = payload.get("pages") if isinstance(payload, dict) else None
        if not isinstance(pages, list) or not pages:
            return None, resp.from_cache

        first = pages[0]
        if not isinstance(first, dict):
            return None, resp.from_cache

        raw_title = first.get("title")
        raw_key = first.get("key")
        slug = raw_key if isinstance(raw_key, str) and raw_key.strip() else None
        if slug is None and isinstance(raw_title, str) and raw_title.strip():
            slug = raw_title.strip().replace(" ", "_")
        if slug is None:
            return None, resp.from_cache

        title = (
            raw_title.strip()
            if isinstance(raw_title, str) and raw_title.strip()
            else slug.replace("_", " ")
        )
        return (slug, title), resp.from_cache

    async def resolve_slug(self, phrase: str) -> tuple[str, str] | None:
        """Resolve a free-text phrase to an exact Wikipedia (slug, display_title) pair."""
        resolved, _from_cache = await self._resolve_slug_with_cache_flag(phrase)
        return resolved

    async def collect(
        self,
        phrase: str,
        *,
        start_date: date | None = None,
        end_date: date | None = None,
        include_edits: bool = False,
    ) -> CollectorResult:
        """Collect daily agent=user pageviews (and optional edits) for a topic."""
        result = CollectorResult(source_engine=SourceEngine.WIKIMEDIA)

        resolved, search_from_cache = await self._resolve_slug_with_cache_flag(phrase)
        if search_from_cache:
            result.cache_hits += 1
        else:
            result.requests_made += 1

        if resolved is None:
            return result

        slug, title = resolved
        encoded_slug = quote(slug, safe="")
        wiki_url = f"https://{self.project}.org/wiki/{encoded_slug}"

        if end_date is None:
            end_date = datetime.now(timezone.utc).date() - timedelta(days=1)
        if start_date is None:
            start_date = end_date - timedelta(days=29)

        start_str = start_date.strftime("%Y%m%d")
        end_str = end_date.strftime("%Y%m%d")

        pv_url = (
            f"{WIKIMEDIA_AQS_BASE}/pageviews/per-article/"
            f"{self.project}/all-access/{AGENT_USER}/{encoded_slug}/daily/{start_str}/{end_str}"
        )
        pv_resp = await self.http.get(
            pv_url,
            source_type="wikimedia",
            expect_json=True,
        )
        if pv_resp.from_cache:
            result.cache_hits += 1
        else:
            result.requests_made += 1

        if pv_resp.status_code != 404:
            payload = pv_resp.json()
            items = payload.get("items") if isinstance(payload, dict) else None
            latest_views: int | None = None
            if isinstance(items, list):
                for item in items:
                    if not isinstance(item, dict):
                        continue
                    bucket = _format_bucket_date(item.get("timestamp"))
                    views = item.get("views")
                    if bucket is None or not isinstance(views, int) or isinstance(views, bool):
                        continue
                    latest_views = views
                    result.snapshots.append(
                        TrendSnapshot(
                            source="wikimedia_pageviews",
                            entity_key=slug,
                            geo="ALL",
                            bucket_date=bucket,
                            metric_value=views,
                            reference_url=wiki_url,
                        )
                    )
            if latest_views is not None:
                result.queries.append(
                    IncomingQuery(
                        raw_phrase=title,
                        source_engine=SourceEngine.WIKIMEDIA,
                        relevance_score=latest_views,
                        rank_position=1,
                        seed_query=phrase,
                        reference_url=wiki_url,
                    )
                )

        if include_edits:
            edits_url = (
                f"{WIKIMEDIA_AQS_BASE}/edits/per-page/"
                f"{self.project}/{encoded_slug}/{AGENT_USER}/daily/{start_str}/{end_str}"
            )
            edits_resp = await self.http.get(
                edits_url,
                source_type="wikimedia",
                expect_json=True,
            )
            if edits_resp.from_cache:
                result.cache_hits += 1
            else:
                result.requests_made += 1

            if edits_resp.status_code != 404:
                for bucket, edits in _extract_edit_records(edits_resp.json()):
                    result.snapshots.append(
                        TrendSnapshot(
                            source="wikimedia_edits",
                            entity_key=slug,
                            geo="ALL",
                            bucket_date=bucket,
                            metric_value=edits,
                            reference_url=wiki_url,
                        )
                    )

        return result
