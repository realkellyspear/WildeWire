"""Markdown editorial brief renderer for WildeWire."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from datetime import datetime, timezone
from typing import Any

from wildewire.models import IntentBucket, StoredQuery
from wildewire.storage.ranking import compute_seed_relevance, rank_queries_for_seed

TELEMETRY_ENGINES: tuple[str, ...] = (
    "google_web",
    "google_yt",
    "bing",
    "trends_rss",
    "wikimedia",
    "hn_algolia",
)

ENGINE_LABELS: dict[str, str] = {
    "google_web": "Google",
    "google_yt": "YouTube",
    "bing": "Bing",
    "trends_rss": "Trends",
    "wikimedia": "Wikipedia",
    "hn_algolia": "Hacker News",
}


def format_engine_label(engine: str) -> str:
    """Map internal collector IDs to writer-friendly display names."""
    return ENGINE_LABELS.get(engine, engine)


def _md_cell(value: Any) -> str:
    if value is None:
        return "-"
    return str(value).replace("|", "\\|").replace("\r", " ").replace("\n", " ").strip()


def _format_row_date(iso_str: str | None) -> str:
    if not iso_str:
        return "-"
    return iso_str[:10]


def _render_unclassified_table(
    lines: list[str],
    queries: Sequence[StoredQuery],
) -> None:
    lines.extend(
        [
            "| # | Phrase | Primary Engine | Score | Engines | Hits | First Seen |",
            "|---:|---|---|---:|---:|---:|---|",
        ]
    )
    for idx, q in enumerate(queries, start=1):
        lines.append(
            "| "
            + " | ".join(
                [
                    str(idx),
                    _md_cell(q.display_phrase),
                    f"`{_md_cell(format_engine_label(q.source_engine))}`",
                    _md_cell(q.relevance_score),
                    str(q.cross_engine_count),
                    str(q.observation_count),
                    _format_row_date(q.first_seen_at),
                ]
            )
            + " |"
        )


def render_editorial_brief(
    *,
    seed: str | None,
    classified_rows: Sequence[dict[str, Any]],
    fallback_queries: Sequence[StoredQuery] = (),
    llm_used: bool = True,
    note: str | None = None,
    collector_hits: Mapping[str, int] | None = None,
    generated_at: datetime | None = None,
) -> str:
    """Render a ranked Markdown editorial brief, deprioritizing commodity and off-topic rows."""
    ts = (generated_at or datetime.now(timezone.utc)).astimezone(timezone.utc)
    has_seed = bool(seed and seed.strip())
    scope_label = seed.strip() if has_seed else "All Stored Queries"
    mode_label = (
        "Local Qwen3 Triage"
        if llm_used and classified_rows
        else "Tier 0 Signal Only (--no-llm)"
    )

    lines: list[str] = [
        f"# WildeWire Editorial Brief: {scope_label}",
        "",
        f"- **Generated (UTC):** {ts.strftime('%Y-%m-%d %H:%M UTC')}",
        f"- **Mode:** {mode_label}",
    ]
    if collector_hits is not None:
        telemetry = " | ".join(
            f"{format_engine_label(eng)}: {collector_hits.get(eng, 0)}"
            for eng in TELEMETRY_ENGINES
        )
        lines.append(f"- **Collector Hits:** {telemetry}")
    if note:
        lines.append(f"- **Note:** {note}")
    lines.append("")

    if classified_rows:
        high_leverage: list[dict[str, Any]] = []
        commodity_rows: list[dict[str, Any]] = []
        off_topic_rows: list[dict[str, Any]] = []

        for row in classified_rows:
            if row.get("intent_bucket") == IntentBucket.COMMODITY_DEFINITION.value:
                commodity_rows.append(row)
                continue
            if has_seed and seed is not None:
                phrase = str(row.get("display_phrase") or "")
                if not compute_seed_relevance(phrase, seed).is_on_topic:
                    off_topic_rows.append(row)
                    continue
            high_leverage.append(row)

        lines.append(f"## Top Editorial Angles ({len(high_leverage)})")
        lines.append("")
        if high_leverage:
            lines.extend(
                [
                    "| Rating | Intent Bucket | Topic | Phrase | Score | Engines | First Seen | Rationale |",
                    "|---:|---|---|---|---:|---:|---|---|",
                ]
            )
            for row in high_leverage:
                lines.append(
                    "| "
                    + " | ".join(
                        [
                            f"{row['angle_score']}/5",
                            f"`{_md_cell(row['intent_bucket'])}`",
                            _md_cell(row.get("canonical_topic")),
                            _md_cell(row.get("display_phrase")),
                            _md_cell(row.get("relevance_score")),
                            _md_cell(row.get("cross_engine_count")),
                            _format_row_date(row.get("first_seen_at")),
                            _md_cell(row.get("rationale")),
                        ]
                    )
                    + " |"
                )
        else:
            lines.append("_No high-leverage non-commodity angles were classified for this scope._")
        lines.append("")

        if commodity_rows:
            lines.append(
                f"## Auto-Deprioritized: Commodity Definitions (`commodity_definition`, {len(commodity_rows)})"
            )
            lines.append("")
            lines.extend(
                [
                    "| Rating | Topic | Phrase | Score | Engines | Rationale |",
                    "|---:|---|---|---:|---:|---|",
                ]
            )
            for row in commodity_rows:
                lines.append(
                    "| "
                    + " | ".join(
                        [
                            f"{row['angle_score']}/5",
                            _md_cell(row.get("canonical_topic")),
                            _md_cell(row.get("display_phrase")),
                            _md_cell(row.get("relevance_score")),
                            _md_cell(row.get("cross_engine_count")),
                            _md_cell(row.get("rationale")),
                        ]
                    )
                    + " |"
                )
            lines.append("")

        if off_topic_rows:
            lines.append(
                f"## Less Relevant Results ({len(off_topic_rows)})"
            )
            lines.append("")
            lines.extend(
                [
                    "| Rating | Intent Bucket | Topic | Phrase | Score | Engines | Rationale |",
                    "|---:|---|---|---|---:|---:|---|",
                ]
            )
            for row in off_topic_rows:
                lines.append(
                    "| "
                    + " | ".join(
                        [
                            f"{row['angle_score']}/5",
                            f"`{_md_cell(row['intent_bucket'])}`",
                            _md_cell(row.get("canonical_topic")),
                            _md_cell(row.get("display_phrase")),
                            _md_cell(row.get("relevance_score")),
                            _md_cell(row.get("cross_engine_count")),
                            _md_cell(row.get("rationale")),
                        ]
                    )
                    + " |"
                )
            lines.append("")
        return "\n".join(lines).rstrip() + "\n"

    ranked = rank_queries_for_seed(fallback_queries, seed=seed if has_seed else None)
    on_topic: list[StoredQuery] = []
    off_topic: list[StoredQuery] = []
    for q, rel, _score in ranked:
        if rel is not None and not rel.is_on_topic:
            off_topic.append(q)
        else:
            on_topic.append(q)

    lines.append(f"## Top Live Search Signals ({len(on_topic)})")
    lines.append("")
    if on_topic:
        _render_unclassified_table(lines, on_topic)
    else:
        lines.append("_No on-topic queries found in radar.db for this scope._")
    lines.append("")

    if off_topic:
        lines.append(f"## Less Relevant Results ({len(off_topic)})")
        lines.append("")
        _render_unclassified_table(lines, off_topic)
        lines.append("")

    return "\n".join(lines).rstrip() + "\n"
