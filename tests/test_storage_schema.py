"""Tests for SQLite schema, normalization, upserts, and FTS5 sync triggers."""

from __future__ import annotations

from datetime import datetime, timezone

import aiosqlite
import pytest
from pydantic import ValidationError

from wildewire.config import WildeWireSettings
from wildewire.models import IncomingQuery, IntentBucket, IntentClassification, SourceEngine
from wildewire.storage.db import RadarDB
from wildewire.storage.normalize import (
    normalize_phrase,
    sanitize_fts_porter_query,
    sanitize_fts_trigram_query,
)


async def test_sqlite_pragmas_and_schema_version(radar_db: RadarDB) -> None:
    async with radar_db.conn.execute("PRAGMA journal_mode;") as cur:
        mode = (await cur.fetchone())[0]
    async with radar_db.conn.execute("PRAGMA foreign_keys;") as cur:
        fk = (await cur.fetchone())[0]
    async with radar_db.conn.execute("PRAGMA user_version;") as cur:
        version = (await cur.fetchone())[0]

    assert str(mode).lower() == "wal"
    assert fk == 1
    assert version == 1


def test_normalize_phrase_rules() -> None:
    assert normalize_phrase("  Ｗｈｙ   I  Cancelled  Notion!! ") == "why i cancelled notion"
    assert normalize_phrase("Notion's  API_rate-limit?") == "notions api rate limit"
    assert normalize_phrase("Can’t migrate from Jira") == "cant migrate from jira"
    assert normalize_phrase("   ---   ") == ""


def test_config_rejects_greedy_decoding() -> None:
    with pytest.raises(ValidationError):
        WildeWireSettings(llm_temperature=0.0)


async def test_upsert_query_longitudinal_and_cross_engine(radar_db: RadarDB) -> None:
    t1 = datetime(2026, 12, 1, 10, 0, tzinfo=timezone.utc)
    t2 = datetime(2026, 12, 8, 10, 0, tzinfo=timezone.utc)
    t3 = datetime(2026, 12, 10, 10, 0, tzinfo=timezone.utc)

    q1 = await radar_db.upsert_query(
        IncomingQuery(
            raw_phrase="why cancel notion",
            source_engine=SourceEngine.BING,
            relevance_score=600,
            rank_position=4,
            observed_at=t2,
        )
    )
    assert q1.cross_engine_count == 1
    assert q1.observation_count == 1
    assert q1.best_rank == 4

    # Earlier timestamp + higher relevance from Google Web should update score/source and lower first_seen_at
    q2 = await radar_db.upsert_query(
        IncomingQuery(
            raw_phrase="Why Cancel Notion?",
            source_engine=SourceEngine.GOOGLE_WEB,
            relevance_score=1150,
            rank_position=2,
            observed_at=t1,
        )
    )
    assert q2.id == q1.id
    assert q2.first_seen_at == t1.isoformat()
    assert q2.last_seen_at == t2.isoformat()
    assert q2.relevance_score == 1150
    assert q2.source_engine == "google_web"
    assert q2.display_phrase == "Why Cancel Notion?"
    assert q2.best_rank == 2
    assert q2.cross_engine_count == 2
    assert q2.observation_count == 2

    # Repeat observation on existing engine advances last_seen_at without inflating cross_engine_count
    q3 = await radar_db.upsert_query(
        IncomingQuery(
            raw_phrase="why cancel notion",
            source_engine=SourceEngine.BING,
            relevance_score=500,
            rank_position=5,
            observed_at=t3,
        )
    )
    assert q3.last_seen_at == t3.isoformat()
    assert q3.relevance_score == 1150
    assert q3.best_rank == 2
    assert q3.cross_engine_count == 2
    assert q3.observation_count == 3


async def test_fts5_external_content_triggers_and_integrity(radar_db: RadarDB) -> None:
    q1 = await radar_db.upsert_query(
        IncomingQuery(
            raw_phrase="billing surprise after cancelling",
            source_engine=SourceEngine.GOOGLE_WEB,
            relevance_score=1100,
        )
    )
    q2 = await radar_db.upsert_query(
        IncomingQuery(
            raw_phrase="how to billed twice refund",
            source_engine=SourceEngine.GOOGLE_YT,
            relevance_score=900,
        )
    )

    # Porter stemming: 'billed' matches 'billing' / 'billed'
    porter_hits = await radar_db.search_porter("billed")
    hit_ids = [row.id for row, _score in porter_hits]
    assert q1.id in hit_ids
    assert q2.id in hit_ids
    # Negative BM25 values: ascending sort puts better match first
    assert all(score <= 0.0 for _row, score in porter_hits)

    # Trigram substring matching
    trigram_hits = await radar_db.search_trigram("cancell")
    assert [row.id for row, _score in trigram_hits] == [q1.id]

    # Non-phrase update (e.g. canonical_id) does not corrupt FTS5
    await radar_db.mark_duplicate(q2.id, q1.id, 91.0)
    assert await radar_db.check_fts_integrity()

    # Phrase update trigger re-indexes cleanly
    await radar_db.update_normalized_phrase(q2.id, "migrate obsidian to logseq")
    assert q2.id not in [row.id for row, _ in await radar_db.search_porter("billed")]
    assert q2.id in [row.id for row, _ in await radar_db.search_porter("obsidian")]
    assert await radar_db.check_fts_integrity()

    # Delete trigger removes entries cleanly
    await radar_db.delete_query(q1.id)
    assert await radar_db.search_trigram("cancell") == []
    assert await radar_db.check_fts_integrity()


async def test_fts5_special_character_sanitization(radar_db: RadarDB) -> None:
    await radar_db.upsert_query(
        IncomingQuery(
            raw_phrase="c++ vs rust migration guide",
            source_engine=SourceEngine.HN_ALGOLIA,
        )
    )
    for tricky in ['c++ vs "rust"', "OR NOT * :", "x-vs-y"]:
        assert sanitize_fts_porter_query(tricky) is not None or tricky == "OR NOT * :"
        # Must never raise sqlite3.OperationalError
        await radar_db.search_porter(tricky)
        await radar_db.search_trigram(tricky)

    assert sanitize_fts_trigram_query("a b") is None


async def test_intent_classifications_check_constraints(radar_db: RadarDB) -> None:
    q = await radar_db.upsert_query(
        IncomingQuery(
            raw_phrase="why i left linear",
            source_engine=SourceEngine.GOOGLE_WEB,
        )
    )
    row_id = await radar_db.upsert_intent_classification(
        IntentClassification(
            query_id=q.id,
            canonical_topic="linear switching friction",
            intent_bucket=IntentBucket.SWITCHING_COMPARISON,
            angle_score=5,
            rationale="Direct switching and cancellation pain point.",
            model_name="Qwen3-8B-Q4_K_M",
        )
    )
    assert row_id > 0

    with pytest.raises(aiosqlite.IntegrityError):
        await radar_db.conn.execute(
            """
            INSERT INTO intent_classifications
                (query_id, canonical_topic, intent_bucket, angle_score, rationale, model_name, prompt_version, classified_at)
            VALUES (?, 'topic', 'invalid_bucket', 3, 'rationale', 'm', 'v1', '2026-12-15T00:00:00+00:00')
            """,
            (q.id,),
        )

    with pytest.raises(aiosqlite.IntegrityError):
        await radar_db.conn.execute(
            """
            INSERT INTO intent_classifications
                (query_id, canonical_topic, intent_bucket, angle_score, rationale, model_name, prompt_version, classified_at)
            VALUES (?, 'topic', 'buyer_regret_friction', 9, 'rationale', 'm', 'v2', '2026-12-15T00:00:00+00:00')
            """,
            (q.id,),
        )
