"""Deterministic query normalization and safe FTS5 query builders."""

from __future__ import annotations

import re
import unicodedata

_INTRA_WORD_APOSTROPHE_RE = re.compile(r"(?<=\w)['\u2019](?=\w)")
_PUNCT_OR_UNDERSCORE_RE = re.compile(r"[\W_]+", re.UNICODE)
_WHITESPACE_RE = re.compile(r"\s+")


def normalize_phrase(text: str) -> str:
    """Normalize a query phrase with NFKC, lowercasing, and punctuation/space collapse."""
    normalized = unicodedata.normalize("NFKC", text).lower()
    normalized = _INTRA_WORD_APOSTROPHE_RE.sub("", normalized)
    normalized = _PUNCT_OR_UNDERSCORE_RE.sub(" ", normalized)
    return _WHITESPACE_RE.sub(" ", normalized).strip()


def _dedupe_preserve_order(tokens: list[str]) -> list[str]:
    seen: set[str] = set()
    result: list[str] = []
    for tok in tokens:
        if tok and tok not in seen:
            seen.add(tok)
            result.append(tok)
    return result


def _quote_fts_term(term: str) -> str:
    escaped = term.replace('"', '""')
    return f'"{escaped}"'


def sanitize_fts_porter_query(phrase: str) -> str | None:
    """Build a syntax-safe FTS5 porter OR query from normalized tokens."""
    normalized = normalize_phrase(phrase)
    if not normalized:
        return None
    tokens = _dedupe_preserve_order(normalized.split())
    if not tokens:
        return None
    return " OR ".join(_quote_fts_term(tok) for tok in tokens)


def sanitize_fts_trigram_query(phrase: str) -> str | None:
    """Build a syntax-safe FTS5 trigram OR query using 3-char edge anchors and full tokens."""
    normalized = normalize_phrase(phrase)
    if not normalized:
        return None

    terms: list[str] = []
    for tok in normalized.split():
        if len(tok) < 3:
            continue
        if len(tok) >= 5:
            # Edge trigrams allow single-character internal typos to still surface candidates.
            terms.extend((tok[:3], tok[-3:], tok))
        else:
            terms.append(tok)

    unique_terms = _dedupe_preserve_order(terms)[:12]
    if not unique_terms:
        return None
    return " OR ".join(_quote_fts_term(term) for term in unique_terms)
