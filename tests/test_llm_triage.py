"""Offline mock tests for Qwen3 triage, BYOK Weak-SERP scoring, and CLI snipe."""

from __future__ import annotations

import json
from collections.abc import Sequence
from datetime import date
from pathlib import Path

import httpx
import pytest
from aiolimiter import AsyncLimiter
from pydantic import ValidationError
from typer.testing import CliRunner

from wildewire.cli import app, run_snipe
from wildewire.config import WildeWireSettings
from wildewire.llm import (
    EditorialTriager,
    LlamaServerClient,
)
from wildewire.models import IncomingQuery, IntentBucket, SourceEngine
from wildewire.net.client import PoliteHttpClient
from wildewire.plugins import (
    KeywordVolumeResult,
    SerpProvider,
    SerpResultItem,
    SerpSnapshot,
    VolumeProvider,
    score_weak_serp,
)
from wildewire.report import render_editorial_brief
from wildewire.storage.db import RadarDB


async def test_qwen3_request_enforces_non_thinking_and_sampling_params(
    radar_db: RadarDB,
) -> None:
    captured_payloads: list[dict[str, object]] = []

    q = await radar_db.upsert_query(
        IncomingQuery(
            raw_phrase="why i cancelled notion",
            source_engine=SourceEngine.GOOGLE_WEB,
            relevance_score=1200,
        )
    )

    def llm_handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/v1/models":
            return httpx.Response(200, json={"data": [{"id": "Qwen3-8B-Q4_K_M"}]})
        payload = json.loads(request.content.decode("utf-8"))
        captured_payloads.append(payload)
        return httpx.Response(
            200,
            json={
                "choices": [
                    {
                        "message": {
                            "content": json.dumps(
                                {
                                    "items": [
                                        {
                                            "query_id": q.id,
                                            "canonical_topic": "notion cancellation regret",
                                            "intent_bucket": "buyer_regret_friction",
                                            "angle_score": 5,
                                            "rationale": "Signals post-purchase dissatisfaction.",
                                        }
                                    ]
                                }
                            )
                        }
                    }
                ]
            },
        )

    settings = WildeWireSettings()
    async with LlamaServerClient(
        settings, transport=httpx.MockTransport(llm_handler)
    ) as llm:
        assert await llm.health_check() is True
        triager = EditorialTriager(radar_db, llm, settings)
        report = await triager.triage_unclassified()

    assert report.classified == 1
    assert len(captured_payloads) == 1
    sent = captured_payloads[0]
    assert sent["chat_template_kwargs"] == {"enable_thinking": False}
    assert sent["temperature"] == 0.7
    assert sent["top_p"] == 0.8
    assert sent["top_k"] == 20
    assert sent["presence_penalty"] == 0.35
    assert sent["response_format"]["type"] == "json_schema"
    user_msg = sent["messages"][1]["content"]
    assert user_msg.endswith("/no_think")
    assert f'"query_id":{q.id}' in user_msg


def test_greedy_decoding_rejected_by_settings_and_client() -> None:
    with pytest.raises(ValidationError):
        WildeWireSettings(llm_temperature=0.0)

    # Even if an object bypasses Pydantic validation via model_construct, client rejects <= 0
    bad_settings = WildeWireSettings.model_construct(llm_temperature=0.0)
    with pytest.raises(ValueError, match="Greedy decoding"):
        LlamaServerClient(bad_settings)


async def test_strip_think_blocks_and_markdown_fences(radar_db: RadarDB) -> None:
    q = await radar_db.upsert_query(
        IncomingQuery(
            raw_phrase="obsidian vs notion privacy",
            source_engine=SourceEngine.GOOGLE_WEB,
            relevance_score=1050,
        )
    )

    fenced_content = (
        "<think>\nLet me analyze this step by step.\n</think>\n"
        "```json\n"
        + json.dumps(
            {
                "items": [
                    {
                        "query_id": q.id,
                        "canonical_topic": "obsidian vs notion privacy",
                        "intent_bucket": "switching_comparison",
                        "angle_score": 4,
                        "rationale": "Direct comparison focused on local-first privacy.",
                    }
                ]
            }
        )
        + "\n```"
    )

    def llm_handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200, json={"choices": [{"message": {"content": fenced_content}}]}
        )

    settings = WildeWireSettings()
    async with LlamaServerClient(
        settings, transport=httpx.MockTransport(llm_handler)
    ) as llm:
        report = await EditorialTriager(radar_db, llm, settings).triage_unclassified()

    assert report.classified == 1
    assert report.repaired_batches == 0
    rows = await radar_db.list_classified_brief_rows()
    assert len(rows) == 1
    assert rows[0]["intent_bucket"] == IntentBucket.SWITCHING_COMPARISON.value
    assert rows[0]["angle_score"] == 4


async def test_json_repair_fallback_recovers_malformed_json(radar_db: RadarDB) -> None:
    q = await radar_db.upsert_query(
        IncomingQuery(
            raw_phrase="how to export notion database without losing relations",
            source_engine=SourceEngine.HN_ALGOLIA,
            relevance_score=140,
        )
    )

    # Malformed JSON: single quotes, trailing comma, missing outer closing brace
    broken_json = (
        "{'items': [{'query_id': "
        + str(q.id)
        + ", 'canonical_topic': 'notion export relations', "
        + "'intent_bucket': 'unanswered_how_to', 'angle_score': 5, "
        + "'rationale': 'Specific multi-constraint export workflow.',},]"
    )

    def llm_handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200, json={"choices": [{"message": {"content": broken_json}}]}
        )

    settings = WildeWireSettings()
    async with LlamaServerClient(
        settings, transport=httpx.MockTransport(llm_handler)
    ) as llm:
        report = await EditorialTriager(radar_db, llm, settings).triage_unclassified()

    assert report.classified == 1
    assert report.repaired_batches == 1
    assert report.failed_query_ids == []


async def test_binary_batch_split_retry_on_failure(radar_db: RadarDB) -> None:
    queries = await radar_db.upsert_queries(
        [
            IncomingQuery(
                raw_phrase=f"notion workflow question {i}",
                source_engine=SourceEngine.GOOGLE_WEB,
                relevance_score=1000 - i,
            )
            for i in range(4)
        ]
    )

    batch_sizes_seen: list[int] = []

    def llm_handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content.decode("utf-8"))
        prompt_text = body["messages"][1]["content"]
        json_line = prompt_text.splitlines()[1]
        items = json.loads(json_line)
        batch_sizes_seen.append(len(items))

        # Fail the initial 4-item batch; succeed on the two 2-item split retries
        if len(items) == 4:
            return httpx.Response(500, text="simulated grammar overflow")

        return httpx.Response(
            200,
            json={
                "choices": [
                    {
                        "message": {
                            "content": json.dumps(
                                {
                                    "items": [
                                        {
                                            "query_id": it["query_id"],
                                            "canonical_topic": f"topic {it['query_id']}",
                                            "intent_bucket": "unanswered_how_to",
                                            "angle_score": 4,
                                            "rationale": "Recovered via split batch.",
                                        }
                                        for it in items
                                    ]
                                }
                            )
                        }
                    }
                ]
            },
        )

    settings = WildeWireSettings()
    async with LlamaServerClient(
        settings, transport=httpx.MockTransport(llm_handler)
    ) as llm:
        report = await EditorialTriager(
            radar_db, llm, settings, batch_size=4
        ).triage_unclassified()

    assert batch_sizes_seen == [4, 2, 2]
    assert report.split_retries == 1
    assert report.classified == 4
    assert report.failed_query_ids == []


async def test_byok_plugin_abcs_and_weak_serp_scoring() -> None:
    class DummyVolumeProvider(VolumeProvider):
        @property
        def provider_name(self) -> str:
            return "dummy_volume"

        async def fetch_volumes(
            self,
            keywords: Sequence[str],
            *,
            location_code: int = 2840,
            language_code: str = "en",
        ) -> list[KeywordVolumeResult]:
            return [
                KeywordVolumeResult(
                    keyword=kw, monthly_volume=480, provider=self.provider_name
                )
                for kw in keywords
            ]

    class DummySerpProvider(SerpProvider):
        @property
        def provider_name(self) -> str:
            return "dummy_serp"

        async def fetch_serp(
            self,
            query: str,
            *,
            location_code: int = 2840,
            language_code: str = "en",
            include_ai_overview: bool = False,
        ) -> SerpSnapshot:
            return SerpSnapshot(
                query=query,
                provider=self.provider_name,
                has_ai_overview=include_ai_overview,
                ai_overview_cited_domains=["reddit.com", "example.com"],
                organic_results=[
                    SerpResultItem(
                        position=1,
                        url="https://www.reddit.com/r/productivity/comments/1",
                        domain="www.reddit.com",
                        title="Why did everyone leave Notion?",
                        published_date=date(2024, 1, 10),
                        word_count=450,
                    ),
                    SerpResultItem(
                        position=2,
                        url="https://quora.com/why-cancel-notion",
                        domain="quora.com",
                        title="Home",
                        word_count=900,
                    ),
                    SerpResultItem(
                        position=3,
                        url="https://medium.com/some-post",
                        domain="medium.com",
                        title="Pricing",
                    ),
                    SerpResultItem(
                        position=4,
                        url="https://community.example.org/t/1",
                        domain="community.example.org",
                        title="Notion cancellation thread",
                    ),
                    SerpResultItem(
                        position=5,
                        url="https://g2.com/products/notion/reviews",
                        domain="g2.com",
                        title="Notion Reviews 2026",
                    ),
                ],
            )

    vol_provider = DummyVolumeProvider()
    serp_provider = DummySerpProvider()

    vols = await vol_provider.fetch_volumes(["why cancel notion"])
    assert vols[0].monthly_volume == 480

    snap = await serp_provider.fetch_serp(
        "why cancel notion", include_ai_overview=True
    )
    score = score_weak_serp(snap, as_of=date(2026, 12, 15))

    assert score.soft_target_count == 5
    assert score.soft_target_tier == "editorial_void"
    assert score.aio_cites_ugc is True
    assert score.generic_title_count == 2
    assert score.title_mismatch_score > 30.0
    assert score.stale_top3_flag is True
    assert score.thin_top3_flag is True
    assert score.ai_overview_click_discount is True


async def test_snipe_pipeline_and_markdown_deprioritizes_commodity(
    tmp_path: Path,
) -> None:
    def http_handler(request: httpx.Request) -> httpx.Response:
        if request.url.host == "suggestqueries.google.com":
            return httpx.Response(
                200,
                json=[
                    "notion",
                    ["what is notion", "why i cancelled notion"],
                    [],
                    {"google:suggestrelevance": [1300, 1150]},
                ],
            )
        if request.url.host == "hn.algolia.com":
            return httpx.Response(
                200,
                json={
                    "hits": [
                        {
                            "objectID": "99",
                            "title": "Ask HN: Migrating off Notion after pricing hike?",
                            "points": 210,
                            "created_at": "2026-12-10T00:00:00Z",
                        }
                    ]
                },
            )
        return httpx.Response(404)

    def llm_handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/v1/models":
            return httpx.Response(200, json={"data": [{"id": "Qwen3-8B-Q4_K_M"}]})

        body = json.loads(request.content.decode("utf-8"))
        items = json.loads(body["messages"][1]["content"].splitlines()[1])
        classified = []
        for it in items:
            phrase = it["phrase"].lower()
            if "what is" in phrase:
                classified.append(
                    {
                        "query_id": it["query_id"],
                        "canonical_topic": "notion overview",
                        "intent_bucket": "commodity_definition",
                        "angle_score": 1,
                        "rationale": "Generic definition absorbed by AI Overviews.",
                    }
                )
            elif "cancelled" in phrase:
                classified.append(
                    {
                        "query_id": it["query_id"],
                        "canonical_topic": "notion cancellation regret",
                        "intent_bucket": "buyer_regret_friction",
                        "angle_score": 5,
                        "rationale": "Strong buyer regret angle.",
                    }
                )
            else:
                classified.append(
                    {
                        "query_id": it["query_id"],
                        "canonical_topic": "notion migration",
                        "intent_bucket": "switching_comparison",
                        "angle_score": 4,
                        "rationale": "Active switching friction.",
                    }
                )
        return httpx.Response(
            200, json={"choices": [{"message": {"content": json.dumps({"items": classified})}}]}
        )

    settings = WildeWireSettings(db_path=tmp_path / "snipe.db")
    summary = await run_snipe(
        "notion",
        settings=settings,
        engines=("google_web", "hn_algolia"),
        expand_alphabet=False,
        expand_editorial=False,
        http_transport=httpx.MockTransport(http_handler),
        llm_transport=httpx.MockTransport(llm_handler),
    )

    assert summary.llm_used is True
    assert summary.triage is not None
    assert summary.triage.classified == 3

    md = summary.markdown
    top_idx = md.index("## Top Editorial Angles")
    regret_idx = md.index("why i cancelled notion")
    commodity_section_idx = md.index("## Auto-Deprioritized: Commodity Definitions")
    commodity_row_idx = md.index("what is notion")
    assert top_idx < regret_idx < commodity_section_idx < commodity_row_idx


def test_snipe_no_llm_flag_and_cli_commands(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def http_handler(request: httpx.Request) -> httpx.Response:
        if request.url.host == "suggestqueries.google.com":
            return httpx.Response(
                200,
                json=[
                    "linear",
                    ["why switch from linear", "linear pricing issues"],
                    [],
                    {"google:suggestrelevance": [1100, 950]},
                ],
            )
        return httpx.Response(200, json={"hits": []})

    mock_transport = httpx.MockTransport(http_handler)

    class PatchedPoliteHttpClient(PoliteHttpClient):
        def __init__(self, db: RadarDB, settings: WildeWireSettings, **kwargs: object) -> None:
            kwargs["transport"] = mock_transport
            super().__init__(db, settings, **kwargs)

        async def open(self) -> None:
            await super().open()
            self._limiters["suggestqueries.google.com"] = AsyncLimiter(100, 1.0)
            self._limiters["hn.algolia.com"] = AsyncLimiter(100, 1.0)

    monkeypatch.setattr("wildewire.cli.PoliteHttpClient", PatchedPoliteHttpClient)

    db_path = tmp_path / "cli.db"
    brief_path = tmp_path / "brief.md"
    runner = CliRunner()

    snipe_res = runner.invoke(
        app,
        [
            "snipe",
            "linear",
            "--db",
            str(db_path),
            "--output",
            str(brief_path),
            "--no-llm",
            "--engines",
            "google_web,hn_algolia",
            "--no-alphabet",
            "--no-editorial",
        ],
    )
    assert snipe_res.exit_code == 0, snipe_res.output
    assert brief_path.exists()
    brief_text = brief_path.read_text(encoding="utf-8")
    assert "# WildeWire Editorial Brief: linear" in brief_text
    assert "Tier 0 Signal Only (--no-llm)" in brief_text
    assert "why switch from linear" in brief_text

    report_res = runner.invoke(
        app,
        ["report", "--db", str(db_path), "--seed", "linear"],
    )
    assert report_res.exit_code == 0, report_res.output
    assert "why switch from linear" in report_res.output

    status_res = runner.invoke(app, ["status", "--db", str(db_path)])
    assert status_res.exit_code == 0, status_res.output
    assert "canonical_queries" in status_res.output


async def test_tier0_ranking_and_off_topic_bleed_uga_vibe_coding(
    radar_db: RadarDB,
) -> None:
    seed = "UGA Vibe Coding"

    # Simulate Bing returning "uga vibe coding" across 37 probes with relevance_score=None
    for i in range(37):
        await radar_db.upsert_query(
            IncomingQuery(
                raw_phrase="uga vibe coding",
                source_engine=SourceEngine.BING,
                relevance_score=None,
                seed_query=seed,
                modifier=f"mod-{i}",
            )
        )

    # Simulate YouTube returning 1 on-topic hit and 2 off-topic hits with relevance_score=601
    await radar_db.upsert_query(
        IncomingQuery(
            raw_phrase="uga vibe coding tutorial",
            source_engine=SourceEngine.GOOGLE_YT,
            relevance_score=601,
            seed_query=seed,
        )
    )
    await radar_db.upsert_query(
        IncomingQuery(
            raw_phrase="uga bars",
            source_engine=SourceEngine.GOOGLE_YT,
            relevance_score=601,
            seed_query=seed,
        )
    )
    await radar_db.upsert_query(
        IncomingQuery(
            raw_phrase="uga parties",
            source_engine=SourceEngine.GOOGLE_YT,
            relevance_score=601,
            seed_query=seed,
        )
    )

    ranked = await radar_db.list_seed_canonical_queries(seed_filter=seed, limit=10)
    assert [q.normalized_phrase for q in ranked] == [
        "uga vibe coding",
        "uga vibe coding tutorial",
        "uga bars",
        "uga parties",
    ]

    brief = render_editorial_brief(
        seed=seed,
        classified_rows=[],
        fallback_queries=ranked,
        llm_used=False,
    )
    top_idx = brief.index("## Top Live Search Signals (2)")
    bing_idx = brief.index("uga vibe coding |")
    yt_idx = brief.index("uga vibe coding tutorial |")
    off_topic_idx = brief.index("## Less Relevant Results (2)")
    bars_idx = brief.index("uga bars |")
    parties_idx = brief.index("uga parties |")
    assert top_idx < bing_idx < yt_idx < off_topic_idx < bars_idx < parties_idx


async def test_snipe_progress_callback_and_collector_telemetry_header(
    tmp_path: Path,
) -> None:
    def http_handler(request: httpx.Request) -> httpx.Response:
        if request.url.host == "suggestqueries.google.com":
            ds = request.url.params.get("ds")
            if ds == "yt":
                return httpx.Response(200, json=["uga vibe coding", []])
            return httpx.Response(
                200,
                json=[
                    "uga vibe coding",
                    ["uga vibe coding club"],
                    [],
                    {"google:suggestrelevance": [750]},
                ],
            )
        if request.url.host == "api.bing.com":
            return httpx.Response(
                200,
                json={
                    "AS": {
                        "FullResults": 1,
                        "Results": [
                            {"Suggests": [{"Txt": "uga vibe coding hackathon"}]}
                        ],
                    }
                },
            )
        if request.url.host == "trends.google.com":
            return httpx.Response(
                200,
                content=b"<rss version='2.0'><channel></channel></rss>",
            )
        if request.url.host == "hn.algolia.com":
            return httpx.Response(
                200,
                json={
                    "hits": [
                        {
                            "objectID": "111",
                            "title": "The only tourist in Moldova",
                            "points": 500,
                            "created_at": "2026-12-10T00:00:00Z",
                        }
                    ]
                },
            )
        return httpx.Response(404)

    progress_events: list[str] = []
    settings = WildeWireSettings(db_path=tmp_path / "telemetry.db")
    summary = await run_snipe(
        "UGA Vibe Coding",
        settings=settings,
        no_llm=True,
        expand_alphabet=False,
        expand_editorial=False,
        http_transport=httpx.MockTransport(http_handler),
        on_progress=progress_events.append,
    )

    assert any("Scanning Google" in msg for msg in progress_events)
    assert any("Scanning YouTube" in msg for msg in progress_events)
    assert all("google_yt" not in msg and "google_web" not in msg for msg in progress_events)
    assert any("Running FTS5 + RapidFuzz deduplication" in msg for msg in progress_events)
    assert any("Rendering Markdown editorial brief" in msg for msg in progress_events)
    assert summary.scan.engine_hits == {
        "google_web": 1,
        "google_yt": 0,
        "bing": 1,
        "trends_rss": 0,
        "wikimedia": 0,
        "hn_algolia": 0,
    }
    assert (
        "- **Collector Hits:** Google: 1 | YouTube: 0 | Bing: 1 | "
        "Trends: 0 | Wikipedia: 0 | Hacker News: 0"
    ) in summary.markdown
    assert "The only tourist in Moldova" not in summary.markdown

