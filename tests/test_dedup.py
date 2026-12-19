"""Tests for two-stage FTS5 + RapidFuzz hybrid deduplication."""

from __future__ import annotations

from wildewire.models import IncomingQuery, SourceEngine
from wildewire.storage.db import RadarDB
from wildewire.storage.dedup import HybridDeduplicator


async def test_hybrid_dedup_merges_reordered_and_typo_variants(radar_db: RadarDB) -> None:
    canonical = await radar_db.upsert_query(
        IncomingQuery(
            raw_phrase="why i cancelled notion subscription",
            source_engine=SourceEngine.GOOGLE_WEB,
            relevance_score=1200,
        )
    )
    reordered = await radar_db.upsert_query(
        IncomingQuery(
            raw_phrase="notion subscription cancelled why i",
            source_engine=SourceEngine.BING,
            relevance_score=700,
        )
    )
    typo = await radar_db.upsert_query(
        IncomingQuery(
            raw_phrase="why i canceled notion subscription",
            source_engine=SourceEngine.GOOGLE_YT,
            relevance_score=850,
        )
    )
    distinct = await radar_db.upsert_query(
        IncomingQuery(
            raw_phrase="best notion templates for students",
            source_engine=SourceEngine.GOOGLE_WEB,
            relevance_score=1100,
        )
    )

    deduper = HybridDeduplicator(radar_db, threshold=90.0)
    report = await deduper.deduplicate()

    assert report.scanned == 4
    assert report.merged == 2
    assert report.canonical_count == 2

    canonical_row = await radar_db.get_query(canonical.id)
    reordered_row = await radar_db.get_query(reordered.id)
    typo_row = await radar_db.get_query(typo.id)
    distinct_row = await radar_db.get_query(distinct.id)

    assert canonical_row is not None and canonical_row.canonical_id is None
    assert distinct_row is not None and distinct_row.canonical_id is None

    assert reordered_row is not None
    assert reordered_row.canonical_id == canonical.id
    assert reordered_row.dedup_similarity is not None and reordered_row.dedup_similarity >= 90.0

    assert typo_row is not None
    assert typo_row.canonical_id == canonical.id
    assert typo_row.dedup_similarity is not None and typo_row.dedup_similarity >= 90.0

    # No transitive canonical chains: all duplicates point directly to a root
    canonicals = await radar_db.list_canonical_queries()
    assert {q.id for q in canonicals} == {canonical.id, distinct.id}

    # Idempotency on second run
    second_report = await deduper.deduplicate()
    assert second_report.scanned == 2
    assert second_report.merged == 0
    assert second_report.canonical_count == 2
    assert await radar_db.check_fts_integrity()
