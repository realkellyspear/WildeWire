"""Google Web and YouTube autocomplete collector (suggestqueries.google.com)."""

from __future__ import annotations

import json
from collections.abc import Sequence
from datetime import datetime
from typing import Any, Literal

from wildewire.collectors.base import BaseCollector, CollectorResult
from wildewire.collectors.modifiers import expand_seed_queries
from wildewire.models import IncomingQuery, SourceEngine
from wildewire.net.circuit_breaker import CircuitBreakerOpenError
from wildewire.net.client import PoliteHttpClient, PoliteHttpError

GOOGLE_SUGGEST_URL = "https://suggestqueries.google.com/complete/search"


def decode_suggest_payload(content: bytes, content_type: str | None = None) -> Any:
    """Decode Google Suggest bytes using Content-Type charset, UTF-8, or Latin-1 fallback."""
    if content_type:
        for part in content_type.split(";"):
            part = part.strip()
            if part.lower().startswith("charset="):
                charset = part.split("=", 1)[1].strip().strip('"').strip("'")
                if charset:
                    try:
                        return json.loads(content.decode(charset))
                    except (LookupError, UnicodeDecodeError, ValueError):
                        break
    try:
        return json.loads(content.decode("utf-8"))
    except UnicodeDecodeError:
        return json.loads(content.decode("latin-1"))


def parse_google_suggest(
    payload: Any,
    *,
    source_engine: SourceEngine,
    seed_query: str,
    modifier: str | None,
    observed_at: datetime | None = None,
) -> list[IncomingQuery]:
    """Parse client=chrome suggest JSON and safely zip google:suggestrelevance."""
    if not isinstance(payload, list) or len(payload) < 2 or not isinstance(payload[1], list):
        return []

    meta = next((elem for elem in payload[2:] if isinstance(elem, dict)), {})
    raw_relevances = meta.get("google:suggestrelevance")
    relevances: list[Any] = raw_relevances if isinstance(raw_relevances, list) else []

    results: list[IncomingQuery] = []
    for idx, item in enumerate(payload[1]):
        if not isinstance(item, str):
            continue
        phrase = " ".join(item.split())
        if not phrase:
            continue

        score: int | None = None
        if idx < len(relevances):
            raw_score = relevances[idx]
            if isinstance(raw_score, int) and not isinstance(raw_score, bool):
                score = raw_score

        results.append(
            IncomingQuery(
                raw_phrase=phrase,
                source_engine=source_engine,
                relevance_score=score,
                rank_position=idx + 1,
                seed_query=seed_query,
                modifier=modifier,
                observed_at=observed_at,
            )
        )
    return results


class GoogleSuggestCollector(BaseCollector):
    """Harvest autocomplete suggestions and relevance scores for Google Web & YouTube."""

    def __init__(
        self,
        http: PoliteHttpClient,
        *,
        hl: str = "en",
        gl: str = "US",
    ) -> None:
        super().__init__(http)
        self.hl = hl
        self.gl = gl

    async def fetch_one(
        self,
        query: str,
        *,
        vertical: Literal["web", "yt"] = "web",
        seed_query: str | None = None,
        modifier: str | None = None,
    ) -> tuple[list[IncomingQuery], bool]:
        """Fetch and parse a single Google/YouTube autocomplete probe."""
        source_engine = (
            SourceEngine.GOOGLE_YT if vertical == "yt" else SourceEngine.GOOGLE_WEB
        )
        params: dict[str, str] = {
            "client": "chrome",
            "hl": self.hl,
            "gl": self.gl,
            "q": query,
        }
        if vertical == "yt":
            params["ds"] = "yt"

        resp = await self.http.get(
            GOOGLE_SUGGEST_URL,
            params=params,
            source_type="autocomplete",
            expect_json=True,
        )
        payload = decode_suggest_payload(resp.content, resp.content_type)
        parsed = parse_google_suggest(
            payload,
            source_engine=source_engine,
            seed_query=seed_query or query,
            modifier=modifier,
        )
        return parsed, resp.from_cache

    async def collect(
        self,
        seed: str,
        *,
        vertical: Literal["web", "yt"] = "web",
        expand_alphabet: bool = True,
        expand_editorial: bool = True,
        custom_modifiers: Sequence[str] | None = None,
    ) -> CollectorResult:
        """Run recursive seed + modifier expansion across Google Web or YouTube Suggest."""
        source_engine = (
            SourceEngine.GOOGLE_YT if vertical == "yt" else SourceEngine.GOOGLE_WEB
        )
        probes = expand_seed_queries(
            seed,
            include_alphabet=expand_alphabet,
            include_editorial=expand_editorial,
            custom_modifiers=custom_modifiers,
        )

        result = CollectorResult(source_engine=source_engine)
        for probe_query, modifier in probes:
            try:
                items, from_cache = await self.fetch_one(
                    probe_query,
                    vertical=vertical,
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
