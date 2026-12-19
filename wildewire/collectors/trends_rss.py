"""Google Trends RSS collector (trends.google.com/trending/rss)."""

from __future__ import annotations

import re
import xml.etree.ElementTree as ET
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime

from wildewire.collectors.base import BaseCollector, CollectorResult
from wildewire.models import IncomingQuery, SourceEngine, TrendSnapshot
from wildewire.net.client import PoliteHttpClient
from wildewire.storage.normalize import normalize_phrase

TRENDS_RSS_URL = "https://trends.google.com/trending/rss"

_TRAFFIC_RE = re.compile(r"^\s*([0-9][0-9,]*(?:\.[0-9]+)?)\s*([kKmMbB]?)\s*\+?\s*$")
_SUFFIX_MULT = {"": 1, "k": 1_000, "m": 1_000_000, "b": 1_000_000_000}


def parse_approx_traffic(raw: str | None) -> int:
    """Parse coarse Trends traffic strings like '500+', '2,000+', or '50K+' into ints."""
    if not raw:
        return 0
    match = _TRAFFIC_RE.match(raw)
    if not match:
        return 0
    num = float(match.group(1).replace(",", ""))
    mult = _SUFFIX_MULT[match.group(2).lower()]
    return int(num * mult)


def _child_by_localname(elem: ET.Element, local_name: str) -> ET.Element | None:
    for child in elem:
        if child.tag.rsplit("}", 1)[-1] == local_name:
            return child
    return None


def _child_text_by_localname(elem: ET.Element, local_name: str) -> str | None:
    child = _child_by_localname(elem, local_name)
    if child is not None and child.text:
        text = " ".join(child.text.split())
        return text or None
    return None


def _parse_pub_date(raw: str | None) -> datetime:
    if raw:
        try:
            dt = parsedate_to_datetime(raw)
            if dt.tzinfo is None:
                return dt.replace(tzinfo=timezone.utc)
            return dt.astimezone(timezone.utc)
        except (TypeError, ValueError):
            pass
    return datetime.now(timezone.utc)


def _first_reference_url(item: ET.Element) -> str | None:
    news_item = _child_by_localname(item, "news_item")
    if news_item is not None:
        news_url = _child_text_by_localname(news_item, "news_item_url")
        if news_url:
            return news_url
    return _child_text_by_localname(item, "link")


def parse_trends_rss(
    xml_bytes: bytes,
    *,
    geo: str = "US",
) -> tuple[list[IncomingQuery], list[TrendSnapshot]]:
    """Parse Google Trends RSS XML storing only titles, traffic floors, timestamps, and URLs."""
    root = ET.fromstring(xml_bytes)
    items = root.findall(".//item")

    queries: list[IncomingQuery] = []
    snapshots: list[TrendSnapshot] = []

    for idx, item in enumerate(items, start=1):
        title = _child_text_by_localname(item, "title")
        if not title:
            continue
        entity_key = normalize_phrase(title)
        if not entity_key:
            continue

        raw_traffic = _child_text_by_localname(item, "approx_traffic")
        traffic_val = parse_approx_traffic(raw_traffic)
        pub_dt = _parse_pub_date(_child_text_by_localname(item, "pubDate"))
        ref_url = _first_reference_url(item)

        queries.append(
            IncomingQuery(
                raw_phrase=title,
                source_engine=SourceEngine.TRENDS_RSS,
                relevance_score=traffic_val,
                rank_position=idx,
                reference_url=ref_url,
                observed_at=pub_dt,
            )
        )
        snapshots.append(
            TrendSnapshot(
                source="trends_rss",
                entity_key=entity_key,
                geo=geo,
                bucket_date=pub_dt.strftime("%Y-%m-%dT%H:00Z"),
                metric_value=traffic_val,
                metric_label=raw_traffic,
                reference_url=ref_url,
                captured_at=pub_dt,
            )
        )

    return queries, snapshots


class TrendsRssCollector(BaseCollector):
    """Poll the official keyless Google Trends RSS feed."""

    async def collect(self, *, geo: str = "US") -> CollectorResult:
        """Fetch and parse top trending RSS items for a country code."""
        resp = await self.http.get(
            TRENDS_RSS_URL,
            params={"geo": geo},
            source_type="trends_rss",
            expect_json=False,
        )
        queries, snapshots = parse_trends_rss(resp.content, geo=geo)
        return CollectorResult(
            source_engine=SourceEngine.TRENDS_RSS,
            queries=queries,
            snapshots=snapshots,
            requests_made=0 if resp.from_cache else 1,
            cache_hits=1 if resp.from_cache else 0,
        )
