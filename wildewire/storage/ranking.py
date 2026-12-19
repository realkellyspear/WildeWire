"""Deterministic seed relevance scoring and composite Tier 0 ranking."""

from __future__ import annotations

import math
from collections.abc import Sequence
from dataclasses import dataclass

from rapidfuzz import fuzz

from wildewire.models import StoredQuery
from wildewire.storage.normalize import normalize_phrase

STOPWORDS: frozenset[str] = frozenset(
    {
        "a",
        "an",
        "the",
        "of",
        "for",
        "to",
        "in",
        "on",
        "at",
        "by",
        "is",
        "it",
        "or",
        "and",
        "with",
    }
)


@dataclass(frozen=True, slots=True)
class SeedRelevance:
    """Deterministic lexical + fuzzy alignment between a candidate phrase and a seed."""

    matched_tokens: int
    total_seed_tokens: int
    token_coverage: float
    partial_ratio: float
    token_set_ratio: float
    is_on_topic: bool


def _meaningful_tokens(normalized_text: str) -> list[str]:
    tokens = normalized_text.split()
    filtered = [tok for tok in tokens if tok not in STOPWORDS]
    return filtered if filtered else tokens


def _token_matches(seed_tok: str, phrase_tokens: Sequence[str]) -> bool:
    for p_tok in phrase_tokens:
        if seed_tok == p_tok:
            return True
        if len(seed_tok) >= 4 and len(p_tok) >= 4 and seed_tok[:4] == p_tok[:4]:
            return True
    return False


def compute_seed_relevance(phrase: str, seed: str) -> SeedRelevance:
    """Measure token coverage and RapidFuzz partial/set overlap against a seed phrase."""
    norm_phrase = normalize_phrase(phrase)
    norm_seed = normalize_phrase(seed)

    seed_tokens = list(dict.fromkeys(_meaningful_tokens(norm_seed)))
    phrase_tokens = list(dict.fromkeys(_meaningful_tokens(norm_phrase)))

    total_seed_tokens = len(seed_tokens)
    if total_seed_tokens == 0:
        return SeedRelevance(
            matched_tokens=0,
            total_seed_tokens=0,
            token_coverage=1.0,
            partial_ratio=100.0,
            token_set_ratio=100.0,
            is_on_topic=True,
        )

    if not norm_phrase:
        return SeedRelevance(
            matched_tokens=0,
            total_seed_tokens=total_seed_tokens,
            token_coverage=0.0,
            partial_ratio=0.0,
            token_set_ratio=0.0,
            is_on_topic=False,
        )

    matched_tokens = sum(
        1 for tok in seed_tokens if _token_matches(tok, phrase_tokens)
    )
    token_coverage = matched_tokens / total_seed_tokens
    partial_ratio = float(fuzz.partial_ratio(norm_seed, norm_phrase))
    token_set_ratio = float(fuzz.token_set_ratio(norm_seed, norm_phrase))

    if total_seed_tokens == 1:
        is_on_topic = matched_tokens >= 1 or (
            len(norm_phrase) >= len(norm_seed) and partial_ratio >= 85.0
        )
    elif total_seed_tokens == 2:
        is_on_topic = matched_tokens >= 2 or (
            matched_tokens >= 1
            and len(norm_phrase) >= len(norm_seed)
            and partial_ratio >= 85.0
            and token_set_ratio >= 75.0
        )
    else:
        required = max(2, math.ceil(total_seed_tokens * 0.6))
        is_on_topic = matched_tokens >= required or (
            matched_tokens >= 2
            and len(norm_phrase) >= int(len(norm_seed) * 0.8)
            and partial_ratio >= 82.0
            and token_set_ratio >= 75.0
        )

    return SeedRelevance(
        matched_tokens=matched_tokens,
        total_seed_tokens=total_seed_tokens,
        token_coverage=token_coverage,
        partial_ratio=partial_ratio,
        token_set_ratio=token_set_ratio,
        is_on_topic=is_on_topic,
    )


def compute_tier0_score(
    query: StoredQuery,
    seed: str | None = None,
) -> tuple[int, float, SeedRelevance | None]:
    """Compute (on_topic_flag, composite_score, SeedRelevance) for Tier 0 ranking."""
    rel = (
        compute_seed_relevance(query.display_phrase, seed)
        if seed is not None and seed.strip()
        else None
    )
    on_topic_flag = 1 if (rel is None or rel.is_on_topic) else 0

    cross_engine_bonus = max(0, query.cross_engine_count - 1) * 40.0
    observation_score = min(60.0, math.log1p(max(0, query.observation_count)) * 16.0)
    engine_rel_bonus = (
        min(20.0, (max(0, query.relevance_score) / 1300.0) * 20.0)
        if query.relevance_score is not None
        else 0.0
    )
    seed_alignment_bonus = (
        (rel.token_coverage * 25.0) + (rel.partial_ratio / 100.0) * 15.0
        if rel is not None
        else 0.0
    )

    composite = (
        cross_engine_bonus
        + observation_score
        + engine_rel_bonus
        + seed_alignment_bonus
    )
    return on_topic_flag, composite, rel


def rank_queries_for_seed(
    queries: Sequence[StoredQuery],
    seed: str | None = None,
) -> list[tuple[StoredQuery, SeedRelevance | None, float]]:
    """Rank queries so on-topic, cross-engine, high-observation hits outrank single-hit noise."""
    scored: list[tuple[tuple[int, float, int, int, int], StoredQuery, SeedRelevance | None, float]] = []
    for q in queries:
        on_topic_flag, composite, rel = compute_tier0_score(q, seed=seed)
        sort_key = (
            on_topic_flag,
            composite,
            q.cross_engine_count,
            q.observation_count,
            -q.id,
        )
        scored.append((sort_key, q, rel, composite))

    scored.sort(key=lambda entry: entry[0], reverse=True)
    return [(q, rel, composite) for _key, q, rel, composite in scored]
