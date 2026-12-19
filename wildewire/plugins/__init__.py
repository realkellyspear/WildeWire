"""Optional BYOK plugin stubs and Weak-SERP heuristics."""

from wildewire.plugins.base import (
    KeywordVolumeResult,
    SerpProvider,
    SerpResultItem,
    SerpSnapshot,
    VolumeProvider,
)
from wildewire.plugins.weak_serp import (
    DEFAULT_SOFT_TARGET_DOMAINS,
    WeakSerpScore,
    score_weak_serp,
)

__all__ = [
    "DEFAULT_SOFT_TARGET_DOMAINS",
    "KeywordVolumeResult",
    "SerpProvider",
    "SerpResultItem",
    "SerpSnapshot",
    "VolumeProvider",
    "WeakSerpScore",
    "score_weak_serp",
]
