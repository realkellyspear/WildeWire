"""Recorded offline fixture tests for all five Tier 0 collectors."""

from __future__ import annotations

import json
from datetime import date

import httpx
import pytest
from aiolimiter import AsyncLimiter

from wildewire.collectors import (
    ALPHABET_MODIFIERS,
    EDITORIAL_MODIFIERS,
    BingSuggestCollector,
    GoogleSuggestCollector,
    HnAlgoliaCollector,
    TrendsRssCollector,
    WikimediaCollector,
    expand_seed_queries,
    persist_collector_result,
)
from wildewire.config import WildeWireSettings
from wildewire.models import SourceEngine
from wildewire.net.client import PoliteHttpClient
from wildewire.net.policies import WikimediaUserAgentError
from wildewire.storage.db import RadarDB
from wildewire.storage.dedup import HybridDeduplicator


def test_expand_seed_queries_budget() -> None:
    probes = expand_seed_queries("notion")
    assert len(ALPHABET_MODIFIERS) == 26
    assert len(EDITORIAL_MODIFIERS) == 25
    assert len(probes) == 52
    assert probes[0] == ("notion", None)
    assert ("notion a", "a") in probes
    assert ("notion regret", "regret") in probes

    # Custom modifiers deduplicate case-insensitively
    custom = expand_seed_queries(
        "  Notion ",
        include_alphabet=False,
        include_editorial=False,
        custom_modifiers=["Regret", "regret", "pricing"],
    )
    assert custom == [
        ("Notion", None),
        ("Notion Regret", "Regret"),
        ("Notion pricing", "pricing"),
    ]


async def test_google_web_and_youtube_suggest_params_and_parsing(
    radar_db: RadarDB,
) -> None:
    captured_params: list[dict[str, str]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.host == "suggestqueries.google.com"
        assert request.url.path == "/complete/search"
        params = dict(request.url.params)
        captured_params.append(params)
        q = params["q"]
        return httpx.Response(
            200,
            json=[
                q,
                [f"{q} review", f"{q} alternatives"],
                [],
                {
                    "google:suggestrelevance": [1250, 810],
                    "google:verbatimrelevance": 1300,
                },
            ],
        )

    async with PoliteHttpClient(
        radar_db,
        WildeWireSettings(),
        transport=httpx.MockTransport(handler),
    ) as http:
        http._limiters["suggestqueries.google.com"] = AsyncLimiter(100, 1.0)
        collector = GoogleSuggestCollector(http)

        web_res = await collector.collect(
            "linear",
            vertical="web",
            expand_alphabet=False,
            expand_editorial=False,
            custom_modifiers=["vs"],
        )
        yt_res = await collector.collect(
            "linear",
            vertical="yt",
            expand_alphabet=False,
            expand_editorial=False,
        )

    assert len(captured_params) == 3
    for p in captured_params:
        assert p["client"] == "chrome"
        assert p["hl"] == "en"
        assert p["gl"] == "US"
    assert "ds" not in captured_params[0]
    assert "ds" not in captured_params[1]
    assert captured_params[2]["ds"] == "yt"

    assert web_res.source_engine == SourceEngine.GOOGLE_WEB
    assert web_res.requests_made == 2
    assert len(web_res.queries) == 4
    assert web_res.queries[0].relevance_score == 1250
    assert web_res.queries[0].rank_position == 1
    assert web_res.queries[1].relevance_score == 810
    assert web_res.queries[2].modifier == "vs"

    assert yt_res.source_engine == SourceEngine.GOOGLE_YT
    assert yt_res.requests_made == 1
    assert [q.source_engine for q in yt_res.queries] == [
        SourceEngine.GOOGLE_YT,
        SourceEngine.GOOGLE_YT,
    ]


async def test_google_suggest_latin1_and_missing_or_truncated_relevance(
    radar_db: RadarDB,
) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        q = request.url.params["q"]
        if q == "latin1":
            raw = (
                b'["caf\xe9", ["caf\xe9 espresso", "caf\xe9 au lait"], '
                b'[], {"google:suggestrelevance": [1100, 900]}]'
            )
            return httpx.Response(
                200,
                content=raw,
                headers={"Content-Type": "application/json; charset=ISO-8859-1"},
            )
        if q == "no-meta":
            return httpx.Response(200, json=["no-meta", ["alpha", "beta"]])
        # Truncated metadata array (3 suggestions, 1 score)
        return httpx.Response(
            200,
            json=[
                "truncated",
                ["first item", "second item", "third item"],
                [],
                {"google:suggestrelevance": [990]},
            ],
        )

    async with PoliteHttpClient(
        radar_db,
        WildeWireSettings(),
        transport=httpx.MockTransport(handler),
    ) as http:
        http._limiters["suggestqueries.google.com"] = AsyncLimiter(100, 1.0)
        collector = GoogleSuggestCollector(http)

        latin_items, _ = await collector.fetch_one("latin1")
        assert [q.raw_phrase for q in latin_items] == ["café espresso", "café au lait"]
        assert [q.relevance_score for q in latin_items] == [1100, 900]

        no_meta_items, _ = await collector.fetch_one("no-meta")
        assert [q.raw_phrase for q in no_meta_items] == ["alpha", "beta"]
        assert [q.relevance_score for q in no_meta_items] == [None, None]

        trunc_items, _ = await collector.fetch_one("truncated")
        assert [q.raw_phrase for q in trunc_items] == [
            "first item",
            "second item",
            "third item",
        ]
        assert [q.relevance_score for q in trunc_items] == [990, None, None]


async def test_bing_suggest_qsonhs_and_empty_fullresults(radar_db: RadarDB) -> None:
    seen_urls: list[httpx.URL] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen_urls.append(request.url)
        assert request.url.host == "api.bing.com"
        assert request.url.path == "/qsonhs.aspx"
        assert request.url.params["mkt"] == "en-US"
        q = request.url.params["q"]
        if q == "empty-seed":
            return httpx.Response(200, json={"AS": {"Query": q, "FullResults": 0}})
        return httpx.Response(
            200,
            json={
                "AS": {
                    "Query": q,
                    "FullResults": 1,
                    "Results": [
                        {
                            "Type": "AS",
                            "Suggests": [
                                {"Txt": "sqlite wal mode", "Type": "AS"},
                                {"Txt": "sqlite fts5 trigram", "Type": "AS"},
                            ],
                        }
                    ],
                }
            },
        )

    async with PoliteHttpClient(
        radar_db,
        WildeWireSettings(),
        transport=httpx.MockTransport(handler),
    ) as http:
        http._limiters["api.bing.com"] = AsyncLimiter(100, 1.0)
        collector = BingSuggestCollector(http)

        res = await collector.collect(
            "sqlite",
            expand_alphabet=False,
            expand_editorial=False,
        )
        empty_res = await collector.collect(
            "empty-seed",
            expand_alphabet=False,
            expand_editorial=False,
        )

    assert len(seen_urls) == 2
    assert res.source_engine == SourceEngine.BING
    assert [q.raw_phrase for q in res.queries] == [
        "sqlite wal mode",
        "sqlite fts5 trigram",
    ]
    assert [q.rank_position for q in res.queries] == [1, 2]
    assert empty_res.queries == []
    assert empty_res.warnings == []


async def test_trends_rss_parsing_and_data_minimization(radar_db: RadarDB) -> None:
    forbidden_snippet = "COPYRIGHTED_NEWS_SNIPPET_MUST_NOT_PERSIST"
    forbidden_desc = "LONG_RSS_DESCRIPTION_BODY_MUST_NOT_PERSIST"
    xml_payload = f"""<?xml version="1.0" encoding="UTF-8"?>
    <rss version="2.0" xmlns:ht="https://trends.google.com/trending/rss">
      <channel>
        <title>Daily Search Trends</title>
        <item>
          <title>SQLite FTS5</title>
          <ht:approx_traffic>2,000+</ht:approx_traffic>
          <description>{forbidden_desc}</description>
          <pubDate>Tue, 15 Dec 2026 14:00:00 +0000</pubDate>
          <ht:news_item>
            <ht:news_item_title>News Headline</ht:news_item_title>
            <ht:news_item_snippet>{forbidden_snippet}</ht:news_item_snippet>
            <ht:news_item_url>https://example.com/sqlite-fts5</ht:news_item_url>
          </ht:news_item>
        </item>
        <item>
          <title>Qwen3 Local LLM</title>
          <ht:approx_traffic>50K+</ht:approx_traffic>
          <pubDate>Tue, 15 Dec 2026 13:00:00 +0000</pubDate>
          <link>https://trends.google.com/trends/explore?q=qwen3</link>
        </item>
      </channel>
    </rss>""".encode("utf-8")

    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.host == "trends.google.com"
        assert request.url.path == "/trending/rss"
        assert request.url.params["geo"] == "US"
        return httpx.Response(200, content=xml_payload, headers={"Content-Type": "application/xml"})

    async with PoliteHttpClient(
        radar_db,
        WildeWireSettings(),
        transport=httpx.MockTransport(handler),
    ) as http:
        collector = TrendsRssCollector(http)
        res = await collector.collect(geo="US")

    assert res.source_engine == SourceEngine.TRENDS_RSS
    assert res.requests_made == 1
    assert len(res.queries) == 2
    assert res.queries[0].raw_phrase == "SQLite FTS5"
    assert res.queries[0].relevance_score == 2000
    assert res.queries[0].reference_url == "https://example.com/sqlite-fts5"
    assert res.queries[1].relevance_score == 50000

    assert len(res.snapshots) == 2
    assert res.snapshots[0].metric_label == "2,000+"
    assert res.snapshots[0].bucket_date == "2026-12-15T14:00Z"

    q_count, s_count = await persist_collector_result(radar_db, res)
    assert (q_count, s_count) == (2, 2)

    serialized = json.dumps(res.model_dump(mode="json"))
    assert forbidden_snippet not in serialized
    assert forbidden_desc not in serialized

    for table in ("queries", "query_observations", "trend_snapshots"):
        async with radar_db.conn.execute(f"SELECT * FROM {table}") as cur:
            rows_dump = json.dumps([dict(r) for r in await cur.fetchall()])
        assert forbidden_snippet not in rows_dump
        assert forbidden_desc not in rows_dump


async def test_wikimedia_slug_resolution_user_agent_and_404_miss(
    radar_db: RadarDB,
) -> None:
    requested_paths: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requested_paths.append(request.url.raw_path.decode("ascii"))
        if request.url.host == "en.wikipedia.org":
            q = request.url.params["q"]
            if q == "ac/dc band":
                return httpx.Response(
                    200,
                    json={"pages": [{"key": "AC/DC", "title": "AC/DC"}]},
                )
            if q.startswith("missing-topic"):
                return httpx.Response(
                    200,
                    json={"pages": [{"key": "Missing_Page_404", "title": "Missing Page 404"}]},
                )
            return httpx.Response(200, json={"pages": []})

        # AQS metrics endpoints
        path = request.url.path
        if "AC%2FDC" in request.url.raw_path.decode("ascii") and "/pageviews/" in path:
            assert "/all-access/user/" in path
            return httpx.Response(
                200,
                json={
                    "items": [
                        {"timestamp": "2026121300", "views": 12000},
                        {"timestamp": "2026121400", "views": 18500},
                    ]
                },
            )
        if "AC%2FDC" in request.url.raw_path.decode("ascii") and "/edits/" in path:
            assert "/user/daily/" in path
            return httpx.Response(
                200,
                json={
                    "items": [
                        {
                            "results": [
                                {"timestamp": "2026121300", "edits": 4},
                                {"timestamp": "2026121400", "edits": 11},
                            ]
                        }
                    ]
                },
            )
        return httpx.Response(404, json={"type": "not_found"})

    # Missing UA still rejected pre-flight
    async with PoliteHttpClient(
        radar_db,
        WildeWireSettings(wikimedia_user_agent=None),
        transport=httpx.MockTransport(handler),
    ) as bad_http:
        bad_collector = WikimediaCollector(bad_http)
        with pytest.raises(WikimediaUserAgentError):
            await bad_collector.collect("ac/dc band")
    assert requested_paths == []

    # Compliant UA succeeds, encodes slash slug, hardcodes agent=user, and ignores 404s
    settings = WildeWireSettings(
        wikimedia_user_agent="WildeWire/0.1.0 (mailto:research@example.org)",
        circuit_breaker_threshold=3,
    )
    async with PoliteHttpClient(
        radar_db,
        settings,
        transport=httpx.MockTransport(handler),
    ) as http:
        http._limiters["wikimedia.org"] = AsyncLimiter(100, 1.0)
        collector = WikimediaCollector(http)

        res = await collector.collect(
            "ac/dc band",
            start_date=date(2026, 12, 13),
            end_date=date(2026, 12, 14),
            include_edits=True,
        )
        assert len(res.queries) == 1
        assert res.queries[0].raw_phrase == "AC/DC"
        assert res.queries[0].relevance_score == 18500
        assert [s.source for s in res.snapshots] == [
            "wikimedia_pageviews",
            "wikimedia_pageviews",
            "wikimedia_edits",
            "wikimedia_edits",
        ]
        assert any("AC%2FDC" in p for p in requested_paths)

        # 5 consecutive 404 misses must NOT trip the 3-strike circuit breaker
        for i in range(5):
            miss = await collector.collect(
                f"missing-topic-{i}",
                start_date=date(2026, 12, 13),
                end_date=date(2026, 12, 14),
            )
            assert miss.queries == []
            assert miss.snapshots == []

        assert http.breaker.state("wikimedia.org") == "closed"
        assert http.breaker.failure_count("wikimedia.org") == 0


async def test_hn_algolia_search_and_data_minimization(radar_db: RadarDB) -> None:
    forbidden_comment = "LONG_COMMENT_BODY_SHOULD_NEVER_BE_STORED"
    forbidden_story = "PRIVATE_STORY_TEXT_SHOULD_NEVER_BE_STORED"
    forbidden_author = "secret_author_pii_handle"
    seen_paths: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.host == "hn.algolia.com"
        seen_paths.append(request.url.path)
        assert request.url.params["tags"] == "(story,ask_hn)"
        assert request.url.params["restrictSearchableAttributes"] == "title"
        return httpx.Response(
            200,
            json={
                "hits": [
                    {
                        "objectID": "9001",
                        "story_id": 4242,
                        "story_title": "Ask HN: Why did you cancel your SEO SaaS?",
                        "points": 14,
                        "author": forbidden_author,
                        "comment_text": forbidden_comment,
                        "created_at": "2026-12-10T12:00:00Z",
                    },
                    {
                        "objectID": "4242",
                        "story_id": 4242,
                        "title": "Ask HN: Why did you cancel your SEO SaaS?",
                        "points": 182,
                        "author": forbidden_author,
                        "story_text": forbidden_story,
                        "created_at_i": 1796904000,
                    },
                    {
                        "objectID": "4300",
                        "title": "Show HN: Local SQLite FTS5 SEO SaaS radar",
                        "points": 95,
                        "author": forbidden_author,
                        "created_at": "2026-12-11T08:30:00Z",
                    },
                    {
                        "objectID": "4400",
                        "title": "The only tourist in Moldova",
                        "points": 310,
                        "author": forbidden_author,
                        "created_at": "2026-12-12T08:30:00Z",
                    },
                ]
            },
        )

    async with PoliteHttpClient(
        radar_db,
        WildeWireSettings(),
        transport=httpx.MockTransport(handler),
    ) as http:
        http._limiters["hn.algolia.com"] = AsyncLimiter(100, 1.0)
        collector = HnAlgoliaCollector(http)
        rel_res = await collector.collect("seo saas", mode="relevance")
        rec_res = await collector.collect("seo saas", mode="recent")

    assert seen_paths == ["/api/v1/search", "/api/v1/search_by_date"]
    assert len(rel_res.queries) == 2
    assert rel_res.queries[0].raw_phrase == "Ask HN: Why did you cancel your SEO SaaS?"
    assert rel_res.queries[0].relevance_score == 182
    assert rel_res.queries[0].reference_url == "https://news.ycombinator.com/item?id=4242"
    assert len(rec_res.queries) == 2

    await persist_collector_result(radar_db, rel_res)

    serialized = json.dumps(rel_res.model_dump(mode="json"))
    for secret in (forbidden_comment, forbidden_story, forbidden_author):
        assert secret not in serialized

    for table in (
        "queries",
        "query_observations",
        "trend_snapshots",
        "intent_classifications",
        "byok_enrichments",
    ):
        async with radar_db.conn.execute(f"SELECT * FROM {table}") as cur:
            table_dump = json.dumps([dict(r) for r in await cur.fetchall()])
        for secret in (forbidden_comment, forbidden_story, forbidden_author):
            assert secret not in table_dump


async def test_end_to_end_collectors_persist_and_fts_integrity(
    radar_db: RadarDB,
) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        host = request.url.host
        if host == "suggestqueries.google.com":
            return httpx.Response(
                200,
                json=[
                    "notion",
                    ["why i cancelled notion", "notion pricing complaints"],
                    [],
                    {"google:suggestrelevance": [1200, 950]},
                ],
            )
        if host == "api.bing.com":
            return httpx.Response(
                200,
                json={
                    "AS": {
                        "FullResults": 1,
                        "Results": [
                            {"Suggests": [{"Txt": "why i canceled notion"}]}
                        ],
                    }
                },
            )
        if host == "trends.google.com":
            return httpx.Response(
                200,
                content=b"""<rss version="2.0" xmlns:ht="https://trends.google.com/trending/rss">
                <channel><item><title>Notion outage</title><ht:approx_traffic>5,000+</ht:approx_traffic>
                <pubDate>Tue, 15 Dec 2026 12:00:00 +0000</pubDate></item></channel></rss>""",
            )
        if host == "en.wikipedia.org":
            return httpx.Response(
                200,
                json={"pages": [{"key": "Notion_(productivity_software)", "title": "Notion"}]},
            )
        if host == "wikimedia.org":
            return httpx.Response(
                200,
                json={"items": [{"timestamp": "2026121400", "views": 8400}]},
            )
        return httpx.Response(
            200,
            json={
                "hits": [
                    {
                        "objectID": "777",
                        "title": "Ask HN: Alternatives to Notion?",
                        "points": 64,
                        "created_at": "2026-12-12T00:00:00Z",
                    }
                ]
            },
        )

    settings = WildeWireSettings(
        wikimedia_user_agent="WildeWire/0.1.0 (mailto:test@example.org)"
    )
    async with PoliteHttpClient(
        radar_db,
        settings,
        transport=httpx.MockTransport(handler),
    ) as http:
        for h in (
            "suggestqueries.google.com",
            "api.bing.com",
            "trends.google.com",
            "wikimedia.org",
            "hn.algolia.com",
        ):
            http._limiters[h] = AsyncLimiter(100, 1.0)

        results = [
            await GoogleSuggestCollector(http).collect(
                "notion", vertical="web", expand_alphabet=False, expand_editorial=False
            ),
            await GoogleSuggestCollector(http).collect(
                "notion", vertical="yt", expand_alphabet=False, expand_editorial=False
            ),
            await BingSuggestCollector(http).collect(
                "notion", expand_alphabet=False, expand_editorial=False
            ),
            await TrendsRssCollector(http).collect(geo="US"),
            await WikimediaCollector(http).collect(
                "notion",
                start_date=date(2026, 12, 14),
                end_date=date(2026, 12, 14),
            ),
            await HnAlgoliaCollector(http).collect("notion"),
        ]

    for res in results:
        await persist_collector_result(radar_db, res)

    dedup_report = await HybridDeduplicator(radar_db, threshold=90.0).deduplicate()
    assert dedup_report.merged >= 1  # "why i cancelled notion" <-> "why i canceled notion"
    assert await radar_db.check_fts_integrity()
