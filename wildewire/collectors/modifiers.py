"""Alphabet and editorial intent modifier expansion for autocomplete probing."""

from __future__ import annotations

from collections.abc import Sequence

ALPHABET_MODIFIERS: tuple[str, ...] = tuple("abcdefghijklmnopqrstuvwxyz")

EDITORIAL_MODIFIERS: tuple[str, ...] = (
    "how",
    "why",
    "vs",
    "versus",
    "alternative",
    "alternatives",
    "problem",
    "problems",
    "regret",
    "worth it",
    "price",
    "pricing",
    "cancel",
    "refund",
    "hidden fees",
    "migrate from",
    "switch from",
    "review",
    "complaints",
    "broken",
    "slow",
    "not working",
    "better than",
    "pros and cons",
    "downsides",
)


def expand_seed_queries(
    seed: str,
    *,
    include_alphabet: bool = True,
    include_editorial: bool = True,
    custom_modifiers: Sequence[str] | None = None,
) -> list[tuple[str, str | None]]:
    """Expand a seed phrase into (probe_query, modifier_label) pairs without duplicates."""
    base_seed = " ".join(seed.split())
    if not base_seed:
        raise ValueError("seed must be a non-empty string")

    probes: list[tuple[str, str | None]] = [(base_seed, None)]
    seen_queries: set[str] = {base_seed.lower()}

    modifiers: list[str] = []
    if include_alphabet:
        modifiers.extend(ALPHABET_MODIFIERS)
    if include_editorial:
        modifiers.extend(EDITORIAL_MODIFIERS)
    if custom_modifiers:
        modifiers.extend(custom_modifiers)

    for raw_mod in modifiers:
        mod = " ".join(raw_mod.split())
        if not mod:
            continue
        probe = f"{base_seed} {mod}"
        key = probe.lower()
        if key in seen_queries:
            continue
        seen_queries.add(key)
        probes.append((probe, mod))

    return probes
