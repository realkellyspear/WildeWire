"""Typer and Rich CLI for WildeWire search intent discovery and editorial SEO."""

from __future__ import annotations

import asyncio
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path
from typing import Annotated

import httpx
import typer
from pydantic import BaseModel, Field
from rich.console import Console
from rich.table import Table

from wildewire.collectors import (
    BingSuggestCollector,
    GoogleSuggestCollector,
    HnAlgoliaCollector,
    TrendsRssCollector,
    WikimediaCollector,
    persist_collector_result,
)
from wildewire.config import WildeWireSettings
from wildewire.llm import EditorialTriager, LlamaServerClient, TriageReport
from wildewire.models import DedupReport
from wildewire.net.circuit_breaker import CircuitBreakerOpenError
from wildewire.net.client import PoliteHttpClient, PoliteHttpError
from wildewire.net.policies import WikimediaUserAgentError, validate_wikimedia_user_agent
from wildewire.report import format_engine_label, render_editorial_brief
from wildewire.storage.db import RadarDB
from wildewire.storage.dedup import HybridDeduplicator

DEFAULT_ENGINES: tuple[str, ...] = (
    "google_web",
    "google_yt",
    "bing",
    "trends_rss",
    "wikimedia",
    "hn_algolia",
)

app = typer.Typer(
    name="wildewire",
    help="Free, local-first CLI for search intent discovery and editorial SEO.",
    no_args_is_help=True,
)
console = Console()
stderr_console = Console(stderr=True)


class ScanSummary(BaseModel):
    """Summary of a Tier 0 multi-source scan."""

    seed: str
    engines_run: list[str] = Field(default_factory=list)
    engine_hits: dict[str, int] = Field(
        default_factory=lambda: {engine: 0 for engine in DEFAULT_ENGINES}
    )
    queries_persisted: int = 0
    snapshots_persisted: int = 0
    warnings: list[str] = Field(default_factory=list)


class SnipeSummary(BaseModel):
    """Summary of a one-shot snipe pipeline run."""

    scan: ScanSummary
    dedup: DedupReport
    triage: TriageReport | None = None
    llm_used: bool = False
    markdown: str
    warnings: list[str] = Field(default_factory=list)


def _parse_engines(raw_engines: str | None) -> list[str]:
    if not raw_engines or not raw_engines.strip():
        return list(DEFAULT_ENGINES)
    valid = set(DEFAULT_ENGINES)
    parsed: list[str] = []
    for part in raw_engines.split(","):
        token = part.strip().lower()
        if not token:
            continue
        if token not in valid:
            raise ValueError(
                f"Unknown engine {token!r}. Valid engines: {', '.join(DEFAULT_ENGINES)}"
            )
        if token not in parsed:
            parsed.append(token)
    return parsed or list(DEFAULT_ENGINES)


async def run_scan(
    seed: str,
    *,
    settings: WildeWireSettings,
    engines: Sequence[str] | None = None,
    expand_alphabet: bool = True,
    expand_editorial: bool = True,
    geo: str = "US",
    hl: str = "en",
    gl: str = "US",
    mkt: str = "en-US",
    http_transport: httpx.AsyncBaseTransport | None = None,
    on_progress: Callable[[str], None] | None = None,
) -> ScanSummary:
    """Run selected Tier 0 collectors for a seed and persist results into radar.db."""
    selected = list(engines) if engines is not None else list(DEFAULT_ENGINES)
    summary = ScanSummary(seed=seed)

    async with RadarDB(settings.db_path) as db:
        async with PoliteHttpClient(db, settings, transport=http_transport) as http:
            for engine in selected:
                if engine == "wikimedia":
                    try:
                        validate_wikimedia_user_agent(settings.wikimedia_user_agent)
                    except WikimediaUserAgentError as exc:
                        summary.warnings.append(f"Skipped wikimedia: {exc}")
                        continue

                if on_progress is not None:
                    on_progress(f"Scanning {format_engine_label(engine)} for {seed!r}...")

                try:
                    if engine == "google_web":
                        res = await GoogleSuggestCollector(http, hl=hl, gl=gl).collect(
                            seed,
                            vertical="web",
                            expand_alphabet=expand_alphabet,
                            expand_editorial=expand_editorial,
                        )
                    elif engine == "google_yt":
                        res = await GoogleSuggestCollector(http, hl=hl, gl=gl).collect(
                            seed,
                            vertical="yt",
                            expand_alphabet=expand_alphabet,
                            expand_editorial=expand_editorial,
                        )
                    elif engine == "bing":
                        res = await BingSuggestCollector(http, mkt=mkt).collect(
                            seed,
                            expand_alphabet=expand_alphabet,
                            expand_editorial=expand_editorial,
                        )
                    elif engine == "trends_rss":
                        res = await TrendsRssCollector(http).collect(geo=geo)
                    elif engine == "wikimedia":
                        res = await WikimediaCollector(http).collect(
                            seed, include_edits=True
                        )
                    elif engine == "hn_algolia":
                        res = await HnAlgoliaCollector(http).collect(seed)
                    else:
                        summary.warnings.append(f"Unknown engine skipped: {engine}")
                        continue
                except (CircuitBreakerOpenError, PoliteHttpError) as exc:
                    summary.warnings.append(f"{engine} failed: {exc}")
                    continue

                q_cnt, s_cnt = await persist_collector_result(db, res)
                summary.engines_run.append(engine)
                summary.engine_hits[engine] = len(res.queries)
                summary.queries_persisted += q_cnt
                summary.snapshots_persisted += s_cnt
                summary.warnings.extend(res.warnings)

    return summary


async def run_dedup(
    *,
    settings: WildeWireSettings,
    threshold: float | None = None,
) -> DedupReport:
    """Run two-stage FTS5 + RapidFuzz hybrid deduplication on radar.db."""
    async with RadarDB(settings.db_path) as db:
        deduper = HybridDeduplicator(
            db,
            threshold=threshold if threshold is not None else settings.dedup_threshold,
            candidate_limit=settings.dedup_candidate_limit,
        )
        return await deduper.deduplicate()


async def run_triage(
    *,
    settings: WildeWireSettings,
    seed_filter: str | None = None,
    limit: int | None = None,
    batch_size: int | None = None,
    llm_transport: httpx.AsyncBaseTransport | None = None,
) -> TriageReport:
    """Run local Qwen3 triage over unclassified canonical queries in radar.db."""
    async with RadarDB(settings.db_path) as db:
        async with LlamaServerClient(settings, transport=llm_transport) as llm:
            triager = EditorialTriager(db, llm, settings, batch_size=batch_size)
            return await triager.triage_unclassified(
                seed_filter=seed_filter,
                limit=limit,
            )


async def run_report(
    *,
    settings: WildeWireSettings,
    seed_filter: str | None = None,
    limit: int = 100,
    llm_used: bool = True,
    note: str | None = None,
    collector_hits: Mapping[str, int] | None = None,
) -> str:
    """Render a ranked Markdown brief from radar.db."""
    async with RadarDB(settings.db_path) as db:
        classified = await db.list_classified_brief_rows(
            seed_filter=seed_filter,
            limit=limit,
        )
        fallback = (
            []
            if classified
            else await db.list_seed_canonical_queries(
                seed_filter=seed_filter,
                limit=limit,
            )
        )
        resolved_hits = (
            collector_hits
            if collector_hits is not None
            else await db.get_seed_engine_counts(seed_filter=seed_filter)
        )
    return render_editorial_brief(
        seed=seed_filter,
        classified_rows=classified,
        fallback_queries=fallback,
        llm_used=llm_used,
        note=note,
        collector_hits=resolved_hits,
    )


async def run_snipe(
    seed: str,
    *,
    settings: WildeWireSettings,
    no_llm: bool = False,
    engines: Sequence[str] | None = None,
    expand_alphabet: bool = True,
    expand_editorial: bool = True,
    geo: str = "US",
    limit: int = 100,
    http_transport: httpx.AsyncBaseTransport | None = None,
    llm_transport: httpx.AsyncBaseTransport | None = None,
    on_progress: Callable[[str], None] | None = None,
) -> SnipeSummary:
    """One-shot pipeline: scan -> dedup -> triage (unless --no-llm) -> Markdown brief."""
    scan_summary = await run_scan(
        seed,
        settings=settings,
        engines=engines,
        expand_alphabet=expand_alphabet,
        expand_editorial=expand_editorial,
        geo=geo,
        http_transport=http_transport,
        on_progress=on_progress,
    )
    if on_progress is not None:
        on_progress("Running FTS5 + RapidFuzz deduplication...")
    dedup_report = await run_dedup(settings=settings)
    warnings = list(scan_summary.warnings)

    triage_report: TriageReport | None = None
    llm_used = False
    note: str | None = None

    if no_llm:
        note = "LLM triage skipped (--no-llm); showing ranked Tier 0 signals."
    else:
        if on_progress is not None:
            on_progress("Checking local Qwen3 llama-server...")
        async with RadarDB(settings.db_path) as db:
            async with LlamaServerClient(settings, transport=llm_transport) as llm:
                healthy = await llm.health_check()
                if not healthy:
                    msg = (
                        f"llama-server unreachable at {settings.llm_base_url}; "
                        "falling back to Tier 0 signal brief (--no-llm mode)."
                    )
                    warnings.append(msg)
                    note = msg
                else:
                    if on_progress is not None:
                        on_progress("Triaging queries with local Qwen3...")
                    triager = EditorialTriager(db, llm, settings)
                    triage_report = await triager.triage_unclassified(
                        seed_filter=seed,
                        limit=limit,
                    )
                    llm_used = True
                    warnings.extend(triage_report.warnings)

    if on_progress is not None:
        on_progress("Rendering Markdown editorial brief...")
    markdown = await run_report(
        settings=settings,
        seed_filter=seed,
        limit=limit,
        llm_used=llm_used,
        note=note,
        collector_hits=scan_summary.engine_hits,
    )
    return SnipeSummary(
        scan=scan_summary,
        dedup=dedup_report,
        triage=triage_report,
        llm_used=llm_used,
        markdown=markdown,
        warnings=warnings,
    )


def _build_settings(
    *,
    db: Path,
    wikimedia_ua: str | None = None,
    llm_url: str | None = None,
    model: str | None = None,
    threshold: float | None = None,
    batch_size: int | None = None,
) -> WildeWireSettings:
    overrides: dict[str, object] = {"db_path": db}
    if wikimedia_ua is not None:
        overrides["wikimedia_user_agent"] = wikimedia_ua
    if llm_url is not None:
        overrides["llm_base_url"] = llm_url
    if model is not None:
        overrides["llm_model"] = model
    if threshold is not None:
        overrides["dedup_threshold"] = threshold
    if batch_size is not None:
        overrides["llm_batch_size"] = batch_size
    return WildeWireSettings(**overrides)


@app.command()
def scan(
    seed: Annotated[str, typer.Argument(help="Seed phrase to probe across Tier 0 sources.")],
    db: Annotated[Path, typer.Option("--db", help="Path to radar.db.")] = Path("radar.db"),
    engines: Annotated[
        str | None,
        typer.Option("--engines", help="Comma-separated engines (default: all Tier 0)."),
    ] = None,
    no_alphabet: Annotated[
        bool, typer.Option("--no-alphabet", help="Disable a-z suffix expansion.")
    ] = False,
    no_editorial: Annotated[
        bool, typer.Option("--no-editorial", help="Disable editorial intent modifiers.")
    ] = False,
    geo: Annotated[str, typer.Option("--geo", help="Google Trends RSS geo code.")] = "US",
    hl: Annotated[str, typer.Option("--hl", help="Google Suggest language code.")] = "en",
    gl: Annotated[str, typer.Option("--gl", help="Google Suggest country code.")] = "US",
    mkt: Annotated[str, typer.Option("--mkt", help="Bing Suggest market code.")] = "en-US",
    wikimedia_ua: Annotated[
        str | None,
        typer.Option("--wikimedia-ua", help="Compliant Wikimedia contact User-Agent."),
    ] = None,
) -> None:
    """Harvest Tier 0 demand and discourse signals into radar.db."""
    try:
        parsed_engines = _parse_engines(engines)
    except ValueError as exc:
        raise typer.BadParameter(str(exc)) from exc

    settings = _build_settings(db=db, wikimedia_ua=wikimedia_ua)
    with stderr_console.status(f"Scanning {seed!r}...", spinner="line") as spinner:
        summary = asyncio.run(
            run_scan(
                seed,
                settings=settings,
                engines=parsed_engines,
                expand_alphabet=not no_alphabet,
                expand_editorial=not no_editorial,
                geo=geo,
                hl=hl,
                gl=gl,
                mkt=mkt,
                on_progress=lambda msg: spinner.update(msg),
            )
        )
    console.print(
        f"[bold green]Scan complete[/] seed={summary.seed!r} "
        f"engines={','.join(summary.engines_run) or 'none'} "
        f"queries={summary.queries_persisted} snapshots={summary.snapshots_persisted}"
    )
    for warning in summary.warnings:
        console.print(f"[yellow]Warning:[/] {warning}")


@app.command()
def dedup(
    db: Annotated[Path, typer.Option("--db", help="Path to radar.db.")] = Path("radar.db"),
    threshold: Annotated[
        float, typer.Option("--threshold", help="RapidFuzz token_sort_ratio threshold.")
    ] = 90.0,
) -> None:
    """Run two-stage FTS5 + RapidFuzz hybrid deduplication."""
    settings = _build_settings(db=db, threshold=threshold)
    report = asyncio.run(run_dedup(settings=settings, threshold=threshold))
    console.print(
        f"[bold green]Dedup complete[/] scanned={report.scanned} "
        f"merged={report.merged} canonical={report.canonical_count}"
    )


@app.command()
def triage(
    db: Annotated[Path, typer.Option("--db", help="Path to radar.db.")] = Path("radar.db"),
    seed: Annotated[
        str | None, typer.Option("--seed", help="Optional seed filter.")
    ] = None,
    limit: Annotated[
        int | None, typer.Option("--limit", help="Max unclassified queries to triage.")
    ] = None,
    batch_size: Annotated[
        int, typer.Option("--batch-size", help="Queries per Qwen3 batch (1-40).")
    ] = 30,
    llm_url: Annotated[
        str | None, typer.Option("--llm-url", help="llama-server OpenAI base URL.")
    ] = None,
    model: Annotated[
        str | None, typer.Option("--model", help="Model identifier sent to llama-server.")
    ] = None,
) -> None:
    """Classify deduplicated queries offline via local Qwen3 llama-server."""
    settings = _build_settings(
        db=db, llm_url=llm_url, model=model, batch_size=batch_size
    )
    report = asyncio.run(
        run_triage(
            settings=settings,
            seed_filter=seed,
            limit=limit,
            batch_size=batch_size,
        )
    )
    console.print(
        f"[bold green]Triage complete[/] requested={report.total_requested} "
        f"classified={report.classified} failed={len(report.failed_query_ids)} "
        f"repaired={report.repaired_batches} splits={report.split_retries}"
    )
    for warning in report.warnings:
        console.print(f"[yellow]Warning:[/] {warning}")


@app.command()
def report(
    db: Annotated[Path, typer.Option("--db", help="Path to radar.db.")] = Path("radar.db"),
    seed: Annotated[
        str | None, typer.Option("--seed", help="Optional seed filter.")
    ] = None,
    output: Annotated[
        Path | None, typer.Option("--output", "-o", help="Write Markdown brief to file.")
    ] = None,
    limit: Annotated[int, typer.Option("--limit", help="Max rows in brief.")] = 100,
) -> None:
    """Generate a ranked Markdown editorial brief from radar.db."""
    settings = _build_settings(db=db)
    markdown = asyncio.run(run_report(settings=settings, seed_filter=seed, limit=limit))
    if output is not None:
        output.parent.mkdir(parents=True, exist_ok=True)
        output.write_text(markdown, encoding="utf-8")
        console.print(f"[bold green]Wrote brief[/] {output}")
    else:
        typer.echo(markdown, nl=False)


@app.command()
def status(
    db: Annotated[Path, typer.Option("--db", help="Path to radar.db.")] = Path("radar.db"),
) -> None:
    """Display longitudinal counts and intent breakdown from radar.db."""
    async def _fetch() -> dict[str, object]:
        async with RadarDB(db) as conn:
            return await conn.get_status_summary()

    summary = asyncio.run(_fetch())
    table = Table(title=f"WildeWire Status ({db})")
    table.add_column("Metric", style="bold")
    table.add_column("Count", justify="right")
    for key in (
        "total_queries",
        "canonical_queries",
        "merged_duplicates",
        "observations",
        "trend_snapshots",
        "classified_queries",
        "http_cache_entries",
    ):
        table.add_row(key, str(summary[key]))
    console.print(table)


@app.command()
def snipe(
    seed: Annotated[str, typer.Argument(help="Seed phrase for one-shot scan, dedup, triage, and brief.")],
    db: Annotated[Path, typer.Option("--db", help="Path to radar.db.")] = Path("radar.db"),
    output: Annotated[
        Path | None, typer.Option("--output", "-o", help="Write Markdown brief to file.")
    ] = None,
    no_llm: Annotated[
        bool,
        typer.Option("--no-llm", help="Skip local Qwen3 triage and emit Tier 0 signal brief."),
    ] = False,
    engines: Annotated[
        str | None,
        typer.Option("--engines", help="Comma-separated engines (default: all Tier 0)."),
    ] = None,
    no_alphabet: Annotated[
        bool, typer.Option("--no-alphabet", help="Disable a-z suffix expansion.")
    ] = False,
    no_editorial: Annotated[
        bool, typer.Option("--no-editorial", help="Disable editorial intent modifiers.")
    ] = False,
    geo: Annotated[str, typer.Option("--geo", help="Google Trends RSS geo code.")] = "US",
    limit: Annotated[int, typer.Option("--limit", help="Max queries to triage/report.")] = 100,
    wikimedia_ua: Annotated[
        str | None,
        typer.Option("--wikimedia-ua", help="Compliant Wikimedia contact User-Agent."),
    ] = None,
    llm_url: Annotated[
        str | None, typer.Option("--llm-url", help="llama-server OpenAI base URL.")
    ] = None,
    model: Annotated[
        str | None, typer.Option("--model", help="Model identifier sent to llama-server.")
    ] = None,
) -> None:
    """One-shot command: scan -> dedup -> triage -> ranked Markdown editorial brief."""
    try:
        parsed_engines = _parse_engines(engines)
    except ValueError as exc:
        raise typer.BadParameter(str(exc)) from exc

    settings = _build_settings(
        db=db,
        wikimedia_ua=wikimedia_ua,
        llm_url=llm_url,
        model=model,
    )
    with stderr_console.status(f"Sniping {seed!r}...", spinner="line") as spinner:
        summary = asyncio.run(
            run_snipe(
                seed,
                settings=settings,
                no_llm=no_llm,
                engines=parsed_engines,
                expand_alphabet=not no_alphabet,
                expand_editorial=not no_editorial,
                geo=geo,
                limit=limit,
                on_progress=lambda msg: spinner.update(msg),
            )
        )
    if output is not None:
        output.parent.mkdir(parents=True, exist_ok=True)
        output.write_text(summary.markdown, encoding="utf-8")
        console.print(
            f"[bold green]Snipe complete[/] brief={output} "
            f"queries={summary.scan.queries_persisted} merged={summary.dedup.merged} "
            f"llm_used={summary.llm_used}"
        )
    else:
        typer.echo(summary.markdown, nl=False)
