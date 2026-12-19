"""Tests for short-string ranking, HTML/CSV exporters, GUI API bridge, and bundling."""

from __future__ import annotations

import csv
import io
import sys
from pathlib import Path
from typing import Any

from wildewire.cli import ScanSummary, SnipeSummary
from wildewire.config import WildeWireSettings
from wildewire.exporters import BriefData, export_csv, export_html
from wildewire.gui import WildeWireGuiApi
from wildewire.models import DedupReport, IncomingQuery, SourceEngine, StoredQuery
from wildewire.paths import get_asset_path, get_schema_sql_text, get_ui_dir
from wildewire.storage.db import RadarDB
from wildewire.storage.ranking import compute_seed_relevance


def test_short_string_bleed_blocked_for_multiword_seeds() -> None:
    seed = "UGA Vibe Coding"
    assert compute_seed_relevance("uga nd", seed).is_on_topic is False
    assert compute_seed_relevance("uga x", seed).is_on_topic is False
    assert compute_seed_relevance("uga bars", seed).is_on_topic is False
    assert compute_seed_relevance("uga parties", seed).is_on_topic is False

    assert compute_seed_relevance("uga vibe coding", seed).is_on_topic is True
    assert compute_seed_relevance("uga vibe coding hackathon", seed).is_on_topic is True
    assert compute_seed_relevance("vibe coding club at uga", seed).is_on_topic is True

    # Two-word seed blocks single-token short bleed while keeping full matches
    assert compute_seed_relevance("vibe x", "vibe coding").is_on_topic is False
    assert compute_seed_relevance("vibe coding tools", "vibe coding").is_on_topic is True


def test_export_html_self_contained_obsidian_theme_and_escaping() -> None:
    brief = BriefData(
        seed="Notion <script>alert(1)</script>",
        generated_at="2026-12-15 20:00 UTC",
        llm_used=True,
        collector_hits={
            "google_web": 12,
            "google_yt": 4,
            "bing": 9,
            "trends_rss": 0,
            "wikimedia": 1,
            "hn_algolia": 2,
        },
        classified_rows=[
            {
                "query_id": 1,
                "display_phrase": "why i cancelled notion <img src=x onerror=alert(1)>",
                "canonical_topic": "notion cancellation",
                "intent_bucket": "buyer_regret_friction",
                "angle_score": 5,
                "relevance_score": 1150,
                "cross_engine_count": 2,
                "observation_count": 4,
                "source_engine": "google_web",
                "first_seen_at": "2026-12-15T10:00:00+00:00",
                "rationale": "Strong buyer regret friction.",
            },
            {
                "query_id": 2,
                "display_phrase": "what is notion",
                "canonical_topic": "notion overview",
                "intent_bucket": "commodity_definition",
                "angle_score": 1,
                "relevance_score": 1300,
                "cross_engine_count": 2,
                "observation_count": 3,
                "source_engine": "google_web",
                "first_seen_at": "2026-12-15T10:00:00+00:00",
                "rationale": "Commodity definition.",
            },
        ],
        markdown="# Brief",
    )

    rendered = export_html(
        brief,
        header_data_uri="data:image/png;base64,HEADER_TEST",
    )
    for hex_color in ("#09090D", "#1D5CFF", "#0D47A1", "#A8D4FF", "#071436"):
        assert hex_color in rendered
    assert "<title>WildeWire</title>" in rendered
    assert "height: 64px;" in rendered
    assert "LOCAL SEO SIGNAL RADAR" not in rendered
    assert "data:image/png;base64,HEADER_TEST" in rendered
    assert "<details class='drawer'>" in rendered
    assert "Commodity Definitions (1)" in rendered
    assert '<th class="num">Score</th><th class="num">Engines</th>' in rendered
    assert '<div class="note-banner">' not in rendered
    assert "<script>alert(1)</script>" not in rendered
    assert "&lt;script&gt;alert(1)&lt;/script&gt;" in rendered
    assert "<img src=x onerror=alert(1)>" not in rendered


def test_export_csv_classified_and_tier0_modes() -> None:
    classified_brief = BriefData(
        seed="UGA Vibe Coding",
        generated_at="2026-12-15 20:00 UTC",
        llm_used=True,
        collector_hits={"google_web": 2},
        classified_rows=[
            {
                "query_id": 1,
                "display_phrase": "uga vibe coding club",
                "canonical_topic": "campus vibe coding",
                "intent_bucket": "emerging_story_spike",
                "angle_score": 5,
                "relevance_score": 900,
                "cross_engine_count": 2,
                "observation_count": 5,
                "source_engine": "google_web",
                "first_seen_at": "2026-12-15T12:00:00+00:00",
                "rationale": "Campus adoption spike.",
            },
            {
                "query_id": 2,
                "display_phrase": "what is vibe coding",
                "canonical_topic": "vibe coding definition",
                "intent_bucket": "commodity_definition",
                "angle_score": 1,
                "relevance_score": 1200,
                "cross_engine_count": 1,
                "observation_count": 1,
                "source_engine": "google_web",
                "first_seen_at": "2026-12-15T12:00:00+00:00",
                "rationale": "Generic definition.",
            },
        ],
    )
    classified_rows = list(csv.DictReader(io.StringIO(export_csv(classified_brief))))
    assert [r["section"] for r in classified_rows] == [
        "top_angles",
        "commodity_definition",
    ]
    assert classified_rows[0]["phrase"] == "uga vibe coding club"
    assert classified_rows[0]["score"] == "900"
    assert classified_rows[0]["hits"] == "5"

    tier0_brief = BriefData(
        seed="UGA Vibe Coding",
        generated_at="2026-12-15 20:00 UTC",
        llm_used=False,
        fallback_queries=[
            StoredQuery(
                id=1,
                normalized_phrase="uga vibe coding",
                display_phrase="uga vibe coding",
                source_engine="bing",
                relevance_score=None,
                cross_engine_count=1,
                observation_count=37,
                first_seen_at="2026-12-15T12:00:00+00:00",
                last_seen_at="2026-12-15T12:00:00+00:00",
            ),
            StoredQuery(
                id=2,
                normalized_phrase="uga nd",
                display_phrase="uga nd",
                source_engine="google_yt",
                relevance_score=601,
                cross_engine_count=1,
                observation_count=1,
                first_seen_at="2026-12-15T12:00:00+00:00",
                last_seen_at="2026-12-15T12:00:00+00:00",
            ),
        ],
    )
    tier0_rows = list(csv.DictReader(io.StringIO(export_csv(tier0_brief))))
    assert [r["section"] for r in tier0_rows] == [
        "tier0_candidates",
        "low_seed_relevance",
    ]
    assert tier0_rows[0]["phrase"] == "uga vibe coding"
    assert tier0_rows[0]["hits"] == "37"
    assert tier0_rows[1]["score"] == "601"
    assert tier0_rows[1]["on_topic"] == "false"

    tier0_html = export_html(tier0_brief, header_data_uri="data:image/png;base64,HDR")
    assert "Top Live Search Signals (1)" in tier0_html
    assert "Less Relevant Results (1)" in tier0_html
    assert "Auto-Deprioritized: Low Seed Relevance" not in tier0_html
    assert "Top Tier 0 Signal Candidates" not in tier0_html
    assert '<span class="badge">Bing</span>' in tier0_html
    assert '<span class="badge">YouTube</span>' in tier0_html
    assert "<strong>Google</strong>" in tier0_html
    assert "<strong>Hacker News</strong>" in tier0_html
    assert '<th class="num">Score</th><th class="num">Engines</th><th class="num">Hits</th>' in tier0_html
    assert '<div class="note-banner">' not in tier0_html


def test_gui_api_llm_detection_online_and_offline(tmp_path: Path) -> None:
    async def online_probe(_settings: WildeWireSettings) -> bool:
        return True

    async def failing_probe(_settings: WildeWireSettings) -> bool:
        raise RuntimeError("connection refused")

    settings = WildeWireSettings(db_path=tmp_path / "gui_status.db")

    api_online = WildeWireGuiApi(settings, health_check_fn=online_probe)
    assert api_online.check_llm_status() == {
        "online": True,
        "enabled": True,
        "configured": True,
        "label": "Live Search + AI",
    }

    api_offline = WildeWireGuiApi(settings, health_check_fn=failing_probe)
    assert api_offline.check_llm_status() == {
        "online": False,
        "enabled": True,
        "configured": True,
        "label": "Live Search",
    }


def test_gui_api_save_and_load_custom_ai_endpoint(tmp_path: Path) -> None:
    db_path = tmp_path / "radar.db"
    js_events: list[tuple[str, Any]] = []

    async def selective_probe(probe_settings: WildeWireSettings) -> bool:
        return probe_settings.llm_base_url == "http://127.0.0.1:11434/v1"

    api = WildeWireGuiApi(
        WildeWireSettings(db_path=db_path),
        health_check_fn=selective_probe,
        eval_js_fn=lambda fn, payload: js_events.append((fn, payload)),
    )
    # GUI defaults to GHoSt Terminal endpoint
    assert api.settings.llm_base_url == "http://127.0.0.1:5555/v1"

    bad = api.test_ai_connection("not-a-url")
    assert bad["ok"] is False

    offline_res = api.test_ai_connection("http://127.0.0.1:5555/v1")
    assert offline_res["ok"] is True
    assert offline_res["online"] is False

    online_res = api.test_ai_connection("http://127.0.0.1:11434/v1/")
    assert online_res["ok"] is True
    assert online_res["online"] is True
    assert online_res["url"] == "http://127.0.0.1:11434/v1"

    saved = api.save_ai_settings("http://127.0.0.1:11434/v1/")
    assert saved["saved"] is True
    assert saved["llm_base_url"] == "http://127.0.0.1:11434/v1"
    assert saved["online"] is True
    assert saved["label"] == "Live Search + AI"
    assert (tmp_path / "wildewire_config.json").is_file()
    assert (
        "window.__wildewireOnLlmStatus",
        {
            "online": True,
            "enabled": True,
            "configured": True,
            "label": "Live Search + AI",
        },
    ) in js_events

    # Reloading a fresh WildeWireGuiApi pointing at the same radar.db loads the saved URL
    reloaded = WildeWireGuiApi(
        WildeWireSettings(db_path=db_path),
        health_check_fn=selective_probe,
    )
    assert reloaded.settings.llm_base_url == "http://127.0.0.1:11434/v1"
    assert reloaded.ai_enabled is True


def test_gui_api_clear_disable_and_mode_refresh(tmp_path: Path) -> None:
    import json

    db_path = tmp_path / "radar.db"
    js_events: list[tuple[str, Any]] = []
    snipe_calls: list[bool] = []
    probe_calls = 0
    server_online = True

    async def toggleable_probe(_probe_settings: WildeWireSettings) -> bool:
        nonlocal probe_calls
        probe_calls += 1
        return server_online

    async def recording_snipe(
        seed: str,
        *,
        settings: WildeWireSettings,
        no_llm: bool = False,
        expand_alphabet: bool = True,
        expand_editorial: bool = True,
        on_progress: Any = None,
    ) -> SnipeSummary:
        snipe_calls.append(no_llm)
        return SnipeSummary(
            scan=ScanSummary(seed=seed),
            dedup=DedupReport(scanned=0, merged=0, canonical_count=0),
            llm_used=not no_llm,
            markdown=f"# {seed}\n",
        )

    api = WildeWireGuiApi(
        WildeWireSettings(db_path=db_path),
        snipe_fn=recording_snipe,
        health_check_fn=toggleable_probe,
        eval_js_fn=lambda fn, payload: js_events.append((fn, payload)),
    )
    saved = api.save_ai_settings("http://127.0.0.1:11434/v1")
    assert saved["online"] is True

    # Simulate closing the model loader while endpoint remains saved:
    # testing the active URL immediately pushes offline Live Search status without restarting.
    server_online = False
    test_res = api.test_ai_connection("http://127.0.0.1:11434/v1")
    assert test_res["online"] is False
    assert (
        "window.__wildewireOnLlmStatus",
        {
            "online": False,
            "enabled": True,
            "configured": True,
            "label": "Live Search",
        },
    ) in js_events

    # Clearing / disabling AI persists disabled state and skips server probing
    cleared = api.clear_ai_settings()
    assert cleared["cleared"] is True
    assert cleared["enabled"] is False
    assert cleared["llm_base_url"] == ""
    assert cleared["label"] == "Live Search"

    cfg = json.loads((tmp_path / "wildewire_config.json").read_text(encoding="utf-8"))
    assert cfg["ai_enabled"] is False
    assert cfg["llm_base_url"] == ""

    probes_before = probe_calls
    assert api.check_llm_status() == {
        "online": False,
        "enabled": False,
        "configured": False,
        "label": "Live Search",
    }
    assert probe_calls == probes_before

    # Starting snipe even with no_llm=False honors cleared/disabled AI immediately
    api.start_snipe("notion", no_llm=False, fast_mode=True)
    api.wait_for_idle(timeout=5.0)
    assert snipe_calls == [True]

    # Fresh instance loads disabled state from wildewire_config.json
    reloaded = WildeWireGuiApi(
        WildeWireSettings(db_path=db_path),
        health_check_fn=toggleable_probe,
    )
    assert reloaded.ai_enabled is False
    assert reloaded.ai_endpoint_url == ""
    assert reloaded.get_initial_state()["ai_enabled"] is False


def test_gui_api_non_blocking_snipe_and_export_dialog(tmp_path: Path) -> None:
    db_path = tmp_path / "gui_snipe.db"
    settings = WildeWireSettings(db_path=db_path)
    js_events: list[tuple[str, Any]] = []

    async def fake_snipe(
        seed: str,
        *,
        settings: WildeWireSettings,
        no_llm: bool = False,
        expand_alphabet: bool = True,
        expand_editorial: bool = True,
        on_progress: Any = None,
    ) -> SnipeSummary:
        if on_progress is not None:
            on_progress("Scanning bing...")
            on_progress("Rendering Markdown editorial brief...")

        async with RadarDB(settings.db_path) as db:
            await db.upsert_query(
                IncomingQuery(
                    raw_phrase="uga vibe coding",
                    source_engine=SourceEngine.BING,
                    seed_query=seed,
                )
            )

        return SnipeSummary(
            scan=ScanSummary(
                seed=seed,
                engines_run=["bing"],
                engine_hits={
                    "google_web": 0,
                    "google_yt": 0,
                    "bing": 1,
                    "trends_rss": 0,
                    "wikimedia": 0,
                    "hn_algolia": 0,
                },
                queries_persisted=1,
            ),
            dedup=DedupReport(scanned=1, merged=0, canonical_count=1),
            llm_used=False,
            markdown=f"# WildeWire Editorial Brief: {seed}\n",
        )

    saved_targets: dict[str, Path] = {
        ".html": tmp_path / "out.html",
        ".md": tmp_path / "out.md",
        ".csv": tmp_path / "out.csv",
    }

    def fake_save_dialog(default_name: str, _filters: tuple[str, ...]) -> str:
        ext = Path(default_name).suffix
        return str(saved_targets[ext])

    api = WildeWireGuiApi(
        settings,
        snipe_fn=fake_snipe,
        save_dialog_fn=fake_save_dialog,
        eval_js_fn=lambda fn, payload: js_events.append((fn, payload)),
    )

    # Empty seed rejected cleanly
    assert api.start_snipe("   ")["started"] is False

    started = api.start_snipe("UGA Vibe Coding", no_llm=True, fast_mode=True)
    assert started == {"started": True, "seed": "UGA Vibe Coding"}
    api.wait_for_idle(timeout=5.0)

    progress_msgs = [
        payload for fn, payload in js_events if fn == "window.__wildewireOnProgress"
    ]
    assert "Scanning bing..." in progress_msgs
    complete_events = [
        payload for fn, payload in js_events if fn == "window.__wildewireOnComplete"
    ]
    assert len(complete_events) == 1
    assert complete_events[0]["mode"] == "tier0"
    assert complete_events[0]["note"] is None
    assert complete_events[0]["tier0_on_topic"][0]["display_phrase"] == "uga vibe coding"

    for fmt, ext in (("html", ".html"), ("md", ".md"), ("csv", ".csv")):
        res = api.export_brief(fmt)
        assert res["saved"] is True
        assert saved_targets[ext].is_file()
        assert saved_targets[ext].read_text(encoding="utf-8").strip()


def test_paths_and_icon_conversion(tmp_path: Path) -> None:
    repo_root = Path(__file__).resolve().parent.parent
    sys.path.insert(0, str(repo_root))
    try:
        from scripts.build_exe import build_pyinstaller_args, convert_png_to_ico
    finally:
        sys.path.pop(0)

    logo_path = get_asset_path("wildewire_logo.png")
    header_path = get_asset_path("wildewire_app_header.png")
    assert logo_path.is_file()
    assert header_path.is_file()
    index_html = (get_ui_dir() / "index.html").read_text(encoding="utf-8")
    assert "<title>WildeWire</title>" in index_html
    assert "LOCAL SEO SIGNAL RADAR" not in index_html
    assert "Live Search + AI" in index_html
    assert "Skip local AI sorting" in index_html
    assert "Copy Markdown" in index_html
    assert 'id="help-btn"' in index_html
    assert 'id="help-btn-inline"' not in index_html
    assert index_html.count(">Help<") == 1
    assert 'id="ai-settings-trigger"' in index_html
    assert 'id="ai-settings-modal"' in index_html
    assert "Local AI Settings" in index_html
    assert "http://127.0.0.1:5555/v1" in index_html
    for preset_label in (
        "GHoSt (5555)",
        "llama.cpp (8080)",
        "LM Studio (1234)",
        "Ollama (11434)",
        "KoboldCPP (5001)",
    ):
        assert preset_label in index_html
    assert "Test Connection" in index_html
    assert "Disable AI / Clear" in index_html
    assert 'id="ctx-menu"' in index_html
    assert 'data-ctx-action="cut"' in index_html
    assert 'data-ctx-action="copy"' in index_html
    assert 'data-ctx-action="paste"' in index_html
    assert 'data-ctx-action="select-all"' in index_html
    assert 'id="mode-live-search"' in index_html and 'id="mode-live-ai"' in index_html
    assert "How to Read Results &amp; Pick SEO Tags" in index_html
    assert "Picking SEO Tags &amp; Angles" in index_html
    assert 'id="help-close-btn"' in index_html
    assert "Ready to search." in index_html
    assert "Find what people are actually searching for" in index_html
    normalized_html = " ".join(index_html.split())
    assert (
        "Type any topic above and click Snipe to pull live search questions, trends, "
        "and discussions from Google, YouTube, Bing, Wikipedia, and Hacker News."
    ) in normalized_html

    styles_css = (get_ui_dir() / "styles.css").read_text(encoding="utf-8")
    assert "height: 100vh;" in styles_css
    assert "min-height: 0;" in styles_css
    assert "max-height: 480px;" not in styles_css
    assert "cursor: pointer;" in styles_css
    assert "::-webkit-scrollbar" in styles_css
    assert "accent-color: #1D5CFF;" in styles_css
    assert "rgba(168, 212, 255, 0.05) inset" in styles_css
    assert ".help-modal-card" in styles_css
    assert ".context-menu" in styles_css
    assert "user-select: text;" in styles_css

    gui_py = (repo_root / "wildewire" / "gui.py").read_text(encoding="utf-8")
    assert "text_select=True" in gui_py

    app_js = (get_ui_dir() / "app.js").read_text(encoding="utf-8")
    assert "Top Live Search Signals" in app_js
    assert "Less Relevant Results" in app_js
    assert "Auto-Deprioritized: Low Seed Relevance" not in app_js
    assert "Top Tier 0 Signal Candidates" not in app_js
    assert "hits saved" in app_js
    assert "observations saved" not in app_js
    assert "humanizeProgress" in app_js
    assert "clear_ai_settings" in app_js
    assert "switchToLiveSearchMode" in app_js
    assert "switchToLiveAiMode" in app_js
    assert "contextmenu" in app_js
    assert '"Escape"' in app_js
    assert '"Hacker News"' in app_js
    assert '"Wikipedia"' in app_js
    assert '"Hits"' in app_js
    assert '"Score"' in app_js
    assert "▲" in app_js
    assert "▼" in app_js

    assert "CREATE VIRTUAL TABLE IF NOT EXISTS queries_fts_porter" in get_schema_sql_text()

    ico_out = convert_png_to_ico(logo_path, tmp_path / "wildewire.ico")
    assert ico_out.is_file()
    assert ico_out.stat().st_size > 0

    args = build_pyinstaller_args(repo_root, ico_out)
    assert "--windowed" in args
    assert "--onefile" in args
    assert "--icon" in args
    assert str(ico_out) in args
