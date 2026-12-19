"""Multi-format editorial brief exporters (HTML, Markdown, CSV)."""

from __future__ import annotations

import base64
import csv
import html
import io
from typing import Any

from pydantic import BaseModel, Field

from wildewire.models import IntentBucket, StoredQuery
from wildewire.paths import get_asset_path
from wildewire.report import TELEMETRY_ENGINES, format_engine_label
from wildewire.storage.ranking import compute_seed_relevance, rank_queries_for_seed


class BriefData(BaseModel):
    """Structured editorial brief data shared by GUI preview and exporters."""

    seed: str
    generated_at: str
    llm_used: bool
    note: str | None = None
    collector_hits: dict[str, int] = Field(default_factory=dict)
    classified_rows: list[dict[str, Any]] = Field(default_factory=list)
    fallback_queries: list[StoredQuery] = Field(default_factory=list)
    markdown: str = ""


def build_image_data_uri(asset_name: str, *, max_width: int = 240) -> str | None:
    """Load an image asset and return a compact base64 PNG data URI."""
    try:
        path = get_asset_path(asset_name)
    except FileNotFoundError:
        return None

    raw_bytes = path.read_bytes()
    try:
        from PIL import Image

        with Image.open(io.BytesIO(raw_bytes)) as img:
            if max_width > 0 and img.width > max_width:
                ratio = max_width / float(img.width)
                new_size = (max_width, max(1, int(round(img.height * ratio))))
                resized = img.resize(new_size, Image.Resampling.LANCZOS)
                buf = io.BytesIO()
                resized.save(buf, format="PNG", optimize=True)
                raw_bytes = buf.getvalue()
    except Exception:
        # Fall back cleanly to original PNG bytes if Pillow is unavailable
        pass

    encoded = base64.b64encode(raw_bytes).decode("ascii")
    return f"data:image/png;base64,{encoded}"


def partition_classified_rows(
    rows: list[dict[str, Any]],
    seed: str,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]], list[dict[str, Any]]]:
    """Split classified rows into (top_angles, commodity_rows, off_topic_rows)."""
    has_seed = bool(seed.strip())
    top_angles: list[dict[str, Any]] = []
    commodity_rows: list[dict[str, Any]] = []
    off_topic_rows: list[dict[str, Any]] = []

    for row in rows:
        if row.get("intent_bucket") == IntentBucket.COMMODITY_DEFINITION.value:
            commodity_rows.append(row)
            continue
        if has_seed:
            phrase = str(row.get("display_phrase") or "")
            if not compute_seed_relevance(phrase, seed).is_on_topic:
                off_topic_rows.append(row)
                continue
        top_angles.append(row)

    return top_angles, commodity_rows, off_topic_rows


def partition_fallback_queries(
    queries: list[StoredQuery],
    seed: str,
) -> tuple[list[StoredQuery], list[StoredQuery]]:
    """Rank fallback Tier 0 queries and split into (on_topic, off_topic)."""
    ranked = rank_queries_for_seed(queries, seed=seed if seed.strip() else None)
    on_topic: list[StoredQuery] = []
    off_topic: list[StoredQuery] = []
    for q, rel, _score in ranked:
        if rel is not None and not rel.is_on_topic:
            off_topic.append(q)
        else:
            on_topic.append(q)
    return on_topic, off_topic


def export_markdown(brief: BriefData) -> str:
    """Return the Markdown editorial brief."""
    return brief.markdown


def export_csv(brief: BriefData) -> str:
    """Serialize BriefData into clean CSV using stdlib csv.DictWriter."""
    buf = io.StringIO()

    if brief.classified_rows:
        fieldnames = [
            "section",
            "angle_score",
            "intent_bucket",
            "canonical_topic",
            "phrase",
            "score",
            "cross_engine_count",
            "hits",
            "source_engine",
            "first_seen_at",
            "rationale",
        ]
        writer = csv.DictWriter(buf, fieldnames=fieldnames, lineterminator="\n")
        writer.writeheader()
        top_angles, commodity_rows, off_topic_rows = partition_classified_rows(
            brief.classified_rows, brief.seed
        )
        for section, group in (
            ("top_angles", top_angles),
            ("commodity_definition", commodity_rows),
            ("low_seed_relevance", off_topic_rows),
        ):
            for row in group:
                writer.writerow(
                    {
                        "section": section,
                        "angle_score": row.get("angle_score"),
                        "intent_bucket": row.get("intent_bucket"),
                        "canonical_topic": row.get("canonical_topic"),
                        "phrase": row.get("display_phrase"),
                        "score": row.get("relevance_score"),
                        "cross_engine_count": row.get("cross_engine_count"),
                        "hits": row.get("observation_count"),
                        "source_engine": row.get("source_engine"),
                        "first_seen_at": str(row.get("first_seen_at") or "")[:10],
                        "rationale": row.get("rationale"),
                    }
                )
        return buf.getvalue()

    fieldnames = [
        "section",
        "rank",
        "phrase",
        "source_engine",
        "score",
        "cross_engine_count",
        "hits",
        "first_seen_at",
        "on_topic",
    ]
    writer = csv.DictWriter(buf, fieldnames=fieldnames, lineterminator="\n")
    writer.writeheader()
    on_topic, off_topic = partition_fallback_queries(
        brief.fallback_queries, brief.seed
    )
    for section, is_on_topic, group in (
        ("tier0_candidates", True, on_topic),
        ("low_seed_relevance", False, off_topic),
    ):
        for idx, q in enumerate(group, start=1):
            writer.writerow(
                {
                    "section": section,
                    "rank": idx,
                    "phrase": q.display_phrase,
                    "source_engine": q.source_engine,
                    "score": q.relevance_score,
                    "cross_engine_count": q.cross_engine_count,
                    "hits": q.observation_count,
                    "first_seen_at": q.first_seen_at[:10],
                    "on_topic": str(is_on_topic).lower(),
                }
            )
    return buf.getvalue()


def _esc(val: Any) -> str:
    if val is None:
        return "-"
    return html.escape(str(val), quote=True)


def export_html(
    brief: BriefData,
    *,
    header_data_uri: str | None = None,
) -> str:
    """Render a self-contained Obsidian/Cobalt styled HTML5 editorial brief."""
    if header_data_uri is None:
        header_data_uri = build_image_data_uri("wildewire_app_header.png", max_width=760)

    mode_label = (
        "Live Search + AI"
        if brief.llm_used and brief.classified_rows
        else "Live Search"
    )
    header_html = (
        f'<img class="brand-header" src="{_esc(header_data_uri)}" alt="WildeWire">'
        if header_data_uri
        else '<span class="brand-title-fallback">WildeWire</span>'
    )

    telemetry_chips = "".join(
        f'<span class="chip"><strong>{_esc(format_engine_label(eng))}</strong> '
        f"{int(brief.collector_hits.get(eng, 0))}</span>"
        for eng in TELEMETRY_ENGINES
    )

    note_html = (
        f'<div class="note-banner">{_esc(brief.note)}</div>'
        if brief.note
        else ""
    )

    sections_html: list[str] = []
    if brief.classified_rows:
        top_angles, commodity_rows, off_topic_rows = partition_classified_rows(
            brief.classified_rows, brief.seed
        )
        sections_html.append(
            _render_classified_table_html(
                f"Top Editorial Angles ({len(top_angles)})",
                top_angles,
                empty_msg="No high-leverage non-commodity angles classified for this seed.",
            )
        )
        if commodity_rows:
            sections_html.append(
                "<details class='drawer'>"
                f"<summary>Auto-Deprioritized: Commodity Definitions ({len(commodity_rows)})</summary>"
                + _render_classified_table_html("", commodity_rows, empty_msg="")
                + "</details>"
            )
        if off_topic_rows:
            sections_html.append(
                "<details class='drawer'>"
                f"<summary>Less Relevant Results ({len(off_topic_rows)})</summary>"
                + _render_classified_table_html("", off_topic_rows, empty_msg="")
                + "</details>"
            )
    else:
        on_topic, off_topic = partition_fallback_queries(
            brief.fallback_queries, brief.seed
        )
        sections_html.append(
            _render_tier0_table_html(
                f"Top Live Search Signals ({len(on_topic)})",
                on_topic,
                empty_msg="No on-topic signals found for this seed.",
            )
        )
        if off_topic:
            sections_html.append(
                "<details class='drawer'>"
                f"<summary>Less Relevant Results ({len(off_topic)})</summary>"
                + _render_tier0_table_html("", off_topic, empty_msg="")
                + "</details>"
            )

    body_sections = "\n".join(sections_html)
    return f"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1.0">
<title>WildeWire</title>
<style>
  :root {{
    --bg: #09090D;
    --cobalt: #1D5CFF;
    --sapphire: #0D47A1;
    --ice: #A8D4FF;
    --navy: #071436;
    --text: #D8ECFF;
    --white: #FFFFFF;
  }}
  * {{ box-sizing: border-box; }}
  body {{
    margin: 0;
    padding: 32px 20px 56px;
    min-height: 100vh;
    background: linear-gradient(135deg, #071436 0%, #000000 100%);
    background-attachment: fixed;
    color: var(--text);
    font-family: "Segoe UI", system-ui, -apple-system, sans-serif;
    line-height: 1.5;
  }}
  .container {{
    max-width: 1120px;
    margin: 0 auto;
  }}
  .header {{
    display: flex;
    align-items: center;
    justify-content: space-between;
    gap: 18px;
    padding: 20px 24px;
    background: #050508;
    border: 1px solid rgba(168,212,255,0.06);
    border-radius: 14px;
    box-shadow: 0 1px 0 rgba(168,212,255,0.05) inset, 0 12px 32px rgba(0,0,0,0.55), 0 0 24px rgba(29,92,255,0.07);
    flex-wrap: wrap;
  }}
  .brand {{
    display: flex;
    align-items: center;
  }}
  .brand-header {{
    height: 64px;
    width: auto;
    display: block;
    filter: drop-shadow(0 0 10px rgba(29,92,255,0.4));
  }}
  .brand-title-fallback {{
    font-size: 1.6rem;
    font-weight: 800;
    color: var(--white);
  }}
  .meta-block {{
    text-align: right;
  }}
  .pill {{
    display: inline-block;
    padding: 6px 12px;
    border-radius: 999px;
    background: rgba(29,92,255,0.22);
    border: 1px solid var(--cobalt);
    color: var(--white);
    font-size: 0.82rem;
    font-weight: 600;
  }}
  .meta-date {{
    font-size: 0.8rem;
    color: var(--ice);
    margin-top: 6px;
  }}
  .seed-banner {{
    margin-top: 20px;
    padding: 18px 22px;
    background: #050508;
    border: 1px solid rgba(168,212,255,0.06);
    border-radius: 14px;
    box-shadow: 0 1px 0 rgba(168,212,255,0.05) inset, 0 10px 28px rgba(0,0,0,0.55), 0 0 24px rgba(29,92,255,0.07);
  }}
  .seed-banner h1 {{
    margin: 0 0 10px;
    color: var(--white);
    font-size: 1.45rem;
  }}
  .telemetry {{
    display: flex;
    flex-wrap: wrap;
    gap: 8px;
  }}
  .chip {{
    padding: 4px 10px;
    border-radius: 8px;
    background: rgba(9,9,13,0.7);
    border: 1px solid rgba(168,212,255,0.18);
    font-size: 0.8rem;
    color: var(--text);
  }}
  .chip strong {{
    color: var(--ice);
  }}
  .note-banner {{
    margin-top: 12px;
    padding: 10px 14px;
    border-left: 3px solid var(--cobalt);
    background: rgba(13,71,161,0.28);
    color: var(--ice);
    font-size: 0.88rem;
    border-radius: 6px;
  }}
  .card {{
    margin-top: 22px;
    background: #050508;
    border: 1px solid rgba(168,212,255,0.06);
    border-radius: 14px;
    box-shadow: 0 1px 0 rgba(168,212,255,0.05) inset, 0 10px 28px rgba(0,0,0,0.55), 0 0 24px rgba(29,92,255,0.07);
    overflow: hidden;
  }}
  .card h2 {{
    margin: 0;
    padding: 14px 18px;
    font-size: 1.05rem;
    color: var(--white);
    background: rgba(13,71,161,0.38);
    border-bottom: 1px solid rgba(168,212,255,0.15);
  }}
  table {{
    width: 100%;
    border-collapse: collapse;
    font-size: 0.9rem;
  }}
  th {{
    text-align: left;
    padding: 10px 14px;
    color: var(--ice);
    font-weight: 600;
    border-bottom: 1px solid rgba(168,212,255,0.2);
    background: rgba(9,9,13,0.45);
  }}
  td {{
    padding: 10px 14px;
    border-bottom: 1px solid rgba(168,212,255,0.08);
    vertical-align: top;
  }}
  tr:hover td {{
    background: rgba(13,71,161,0.26);
  }}
  .num {{ text-align: right; white-space: nowrap; }}
  .badge {{
    display: inline-block;
    padding: 2px 8px;
    border-radius: 6px;
    background: rgba(29,92,255,0.25);
    border: 1px solid rgba(168,212,255,0.25);
    color: var(--ice);
    font-size: 0.78rem;
    font-family: ui-monospace, Consolas, monospace;
  }}
  .score-badge {{
    display: inline-block;
    padding: 2px 8px;
    border-radius: 6px;
    background: var(--cobalt);
    color: var(--white);
    font-weight: 700;
    font-size: 0.82rem;
  }}
  .phrase {{
    color: var(--white);
    font-weight: 600;
  }}
  .empty {{
    padding: 18px;
    color: var(--ice);
    font-style: italic;
  }}
  details.drawer {{
    margin-top: 18px;
    background: #050508;
    border: 1px solid rgba(168,212,255,0.06);
    border-radius: 14px;
    box-shadow: 0 1px 0 rgba(168,212,255,0.05) inset, 0 10px 28px rgba(0,0,0,0.55), 0 0 24px rgba(29,92,255,0.07);
    overflow: hidden;
  }}
  details.drawer summary {{
    cursor: pointer;
    padding: 12px 18px;
    font-weight: 600;
    color: var(--ice);
    background: rgba(13,71,161,0.22);
  }}
  details.drawer .card {{
    margin-top: 0;
    border: none;
    border-radius: 0;
  }}
  ::-webkit-scrollbar {{
    width: 10px;
    height: 10px;
  }}
  ::-webkit-scrollbar-track {{
    background: #050508;
  }}
  ::-webkit-scrollbar-thumb {{
    background: #071436;
    border: 2px solid #050508;
    border-radius: 999px;
  }}
  ::-webkit-scrollbar-thumb:hover {{
    background: #1D5CFF;
  }}
</style>
</head>
<body>
  <div class="container">
    <header class="header">
      <div class="brand">
        {header_html}
      </div>
      <div class="meta-block">
        <span class="pill">{_esc(mode_label)}</span>
        <div class="meta-date">Generated {_esc(brief.generated_at)}</div>
      </div>
    </header>
    <section class="seed-banner">
      <h1>Editorial Brief: {_esc(brief.seed)}</h1>
      <div class="telemetry">{telemetry_chips}</div>
      {note_html}
    </section>
    {body_sections}
  </div>
</body>
</html>
"""


def _render_classified_table_html(
    title: str,
    rows: list[dict[str, Any]],
    *,
    empty_msg: str,
) -> str:
    heading = f"<h2>{_esc(title)}</h2>" if title else ""
    if not rows:
        return f'<section class="card">{heading}<div class="empty">{_esc(empty_msg)}</div></section>'

    trs: list[str] = []
    for row in rows:
        date_str = str(row.get("first_seen_at") or "")[:10] or "-"
        trs.append(
            "<tr>"
            f'<td class="num"><span class="score-badge">{_esc(row.get("angle_score"))}/5</span></td>'
            f'<td><span class="badge">{_esc(row.get("intent_bucket"))}</span></td>'
            f"<td>{_esc(row.get('canonical_topic'))}</td>"
            f'<td class="phrase">{_esc(row.get("display_phrase"))}</td>'
            f'<td class="num">{_esc(row.get("relevance_score"))}</td>'
            f'<td class="num">{_esc(row.get("cross_engine_count"))}</td>'
            f"<td>{_esc(date_str)}</td>"
            f"<td>{_esc(row.get('rationale'))}</td>"
            "</tr>"
        )
    return (
        f'<section class="card">{heading}'
        "<table><thead><tr>"
        '<th class="num">Rating</th><th>Intent Bucket</th><th>Topic</th>'
        '<th>Phrase</th><th class="num">Score</th><th class="num">Engines</th>'
        "<th>First Seen</th><th>Rationale</th>"
        f"</tr></thead><tbody>{''.join(trs)}</tbody></table></section>"
    )


def _render_tier0_table_html(
    title: str,
    queries: list[StoredQuery],
    *,
    empty_msg: str,
) -> str:
    heading = f"<h2>{_esc(title)}</h2>" if title else ""
    if not queries:
        return f'<section class="card">{heading}<div class="empty">{_esc(empty_msg)}</div></section>'

    trs: list[str] = []
    for idx, q in enumerate(queries, start=1):
        trs.append(
            "<tr>"
            f'<td class="num">{idx}</td>'
            f'<td class="phrase">{_esc(q.display_phrase)}</td>'
            f'<td><span class="badge">{_esc(format_engine_label(q.source_engine))}</span></td>'
            f'<td class="num">{_esc(q.relevance_score)}</td>'
            f'<td class="num">{q.cross_engine_count}</td>'
            f'<td class="num">{q.observation_count}</td>'
            f"<td>{_esc(q.first_seen_at[:10])}</td>"
            "</tr>"
        )
    return (
        f'<section class="card">{heading}'
        "<table><thead><tr>"
        '<th class="num">#</th><th>Phrase</th><th>Primary Engine</th>'
        '<th class="num">Score</th><th class="num">Engines</th>'
        '<th class="num">Hits</th><th>First Seen</th>'
        f"</tr></thead><tbody>{''.join(trs)}</tbody></table></section>"
    )
