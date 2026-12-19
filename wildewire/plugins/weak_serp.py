"""Transparent, domain- and title-level Weak-SERP vulnerability heuristics."""

from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
from typing import Literal

from pydantic import BaseModel, Field
from rapidfuzz import fuzz

from wildewire.plugins.base import SerpSnapshot

DEFAULT_SOFT_TARGET_DOMAINS: frozenset[str] = frozenset(
    {
        "reddit.com",
        "quora.com",
        "medium.com",
        "linkedin.com",
        "facebook.com",
        "stackexchange.com",
        "stackoverflow.com",
        "news.ycombinator.com",
        "g2.com",
        "capterra.com",
        "trustpilot.com",
        "producthunt.com",
        "alternativeto.net",
        "discourse.org",
    }
)

_FORUM_PREFIXES = ("forum.", "forums.", "community.", "discuss.", "discourse.")
_GENERIC_TITLES = frozenset(
    {"home", "pricing", "features", "about", "about us", "contact", "login", "sign up"}
)


class WeakSerpScore(BaseModel):
    """Interpretable SERP opportunity report without proprietary authority scores."""

    query: str
    soft_target_count: int
    soft_target_tier: Literal["none", "moderate", "strong_opening", "editorial_void"]
    aio_cites_ugc: bool
    title_mismatch_score: float
    generic_title_count: int
    stale_top3_flag: bool
    thin_top3_flag: bool
    ai_overview_click_discount: bool
    opportunity_notes: list[str] = Field(default_factory=list)


def _normalize_domain(domain: str) -> str:
    cleaned = domain.strip().lower().rstrip(".")
    if cleaned.startswith("www."):
        cleaned = cleaned[4:]
    return cleaned


def _is_soft_target_domain(
    domain: str,
    soft_domains: frozenset[str] = DEFAULT_SOFT_TARGET_DOMAINS,
) -> bool:
    norm = _normalize_domain(domain)
    if not norm:
        return False
    if any(norm == target or norm.endswith(f".{target}") for target in soft_domains):
        return True
    if any(norm.startswith(prefix) for prefix in _FORUM_PREFIXES):
        return True
    return False


def score_weak_serp(
    snapshot: SerpSnapshot,
    *,
    as_of: date | None = None,
    stale_months: int = 18,
    thin_word_threshold: int = 800,
    soft_domains: frozenset[str] = DEFAULT_SOFT_TARGET_DOMAINS,
) -> WeakSerpScore:
    """Compute soft-target UGC count, title mismatch, staleness, thinness, and AIO discount."""
    today = as_of or datetime.now(timezone.utc).date()
    stale_cutoff = today - timedelta(days=int(stale_months * 30.4375))

    top10 = sorted(snapshot.organic_results, key=lambda r: r.position)[:10]
    soft_target_count = sum(
        1 for item in top10 if _is_soft_target_domain(item.domain, soft_domains)
    )

    if soft_target_count >= 5:
        tier: Literal["none", "moderate", "strong_opening", "editorial_void"] = "editorial_void"
    elif soft_target_count >= 3:
        tier = "strong_opening"
    elif soft_target_count >= 1:
        tier = "moderate"
    else:
        tier = "none"

    aio_cites_ugc = snapshot.has_ai_overview and any(
        _is_soft_target_domain(dom, soft_domains)
        for dom in snapshot.ai_overview_cited_domains
    )

    mismatch_scores: list[float] = []
    generic_title_count = 0
    query_lower = " ".join(snapshot.query.lower().split())

    for item in top10:
        title_clean = " ".join(item.title.lower().split())
        if title_clean in _GENERIC_TITLES:
            generic_title_count += 1
            mismatch_scores.append(95.0)
        else:
            overlap = float(fuzz.token_set_ratio(query_lower, title_clean))
            mismatch_scores.append(max(0.0, 100.0 - overlap))

    avg_mismatch = (
        round(sum(mismatch_scores) / len(mismatch_scores), 2)
        if mismatch_scores
        else 0.0
    )

    top3 = [item for item in top10 if item.position <= 3]
    stale_top3_flag = any(
        item.published_date is not None and item.published_date < stale_cutoff
        for item in top3
    )
    thin_top3_flag = any(
        item.word_count is not None and item.word_count < thin_word_threshold
        for item in top3
    )

    notes: list[str] = []
    if soft_target_count >= 5:
        notes.append(f"Exceptional editorial void: {soft_target_count}/10 UGC/forum targets.")
    elif soft_target_count >= 3:
        notes.append(f"Strong opening: {soft_target_count}/10 UGC/forum targets.")
    if aio_cites_ugc:
        notes.append("AI Overview cites forum/UGC threads; firsthand testing can differentiate.")
    if generic_title_count > 0 or avg_mismatch >= 45.0:
        notes.append(
            f"Title/intent mismatch ({avg_mismatch:.1f}/100, {generic_title_count} generic titles)."
        )
    if stale_top3_flag:
        notes.append(f"Stale top-3 content detected (older than {stale_months} months).")
    if thin_top3_flag:
        notes.append(f"Thin top-3 copy detected (<{thin_word_threshold} words).")
    if snapshot.has_ai_overview:
        notes.append("AI Overview click-discount applies; target experiential depth or 20-40 word citation blocks.")

    return WeakSerpScore(
        query=snapshot.query,
        soft_target_count=soft_target_count,
        soft_target_tier=tier,
        aio_cites_ugc=aio_cites_ugc,
        title_mismatch_score=avg_mismatch,
        generic_title_count=generic_title_count,
        stale_top3_flag=stale_top3_flag,
        thin_top3_flag=thin_top3_flag,
        ai_overview_click_discount=snapshot.has_ai_overview,
        opportunity_notes=notes,
    )
