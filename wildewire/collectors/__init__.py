"""Tier 0 zero-cost signal collectors."""

from wildewire.collectors.base import BaseCollector, CollectorResult, persist_collector_result
from wildewire.collectors.bing_suggest import BingSuggestCollector
from wildewire.collectors.google_suggest import GoogleSuggestCollector
from wildewire.collectors.hn_algolia import HnAlgoliaCollector
from wildewire.collectors.modifiers import (
    ALPHABET_MODIFIERS,
    EDITORIAL_MODIFIERS,
    expand_seed_queries,
)
from wildewire.collectors.trends_rss import TrendsRssCollector
from wildewire.collectors.wikimedia import WikimediaCollector

__all__ = [
    "ALPHABET_MODIFIERS",
    "BaseCollector",
    "BingSuggestCollector",
    "CollectorResult",
    "EDITORIAL_MODIFIERS",
    "GoogleSuggestCollector",
    "HnAlgoliaCollector",
    "TrendsRssCollector",
    "WikimediaCollector",
    "expand_seed_queries",
    "persist_collector_result",
]
