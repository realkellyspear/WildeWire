"""Async SQLite repository for radar.db with WAL mode and external-content FTS5."""

from __future__ import annotations

from collections.abc import Sequence
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import aiosqlite

from wildewire.models import (
    IncomingQuery,
    IntentClassification,
    StoredQuery,
    TrendSnapshot,
)
from wildewire.paths import get_schema_sql_text
from wildewire.storage.normalize import (
    normalize_phrase,
    sanitize_fts_porter_query,
    sanitize_fts_trigram_query,
)
from wildewire.storage.ranking import rank_queries_for_seed

SCHEMA_VERSION = 1


def _to_utc_iso(dt: datetime | None) -> str:
    if dt is None:
        return datetime.now(timezone.utc).isoformat()
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    else:
        dt = dt.astimezone(timezone.utc)
    return dt.isoformat()


def _row_to_stored_query(row: aiosqlite.Row) -> StoredQuery:
    return StoredQuery(
        id=row["id"],
        normalized_phrase=row["normalized_phrase"],
        display_phrase=row["display_phrase"],
        canonical_id=row["canonical_id"],
        dedup_similarity=row["dedup_similarity"],
        source_engine=row["source_engine"],
        relevance_score=row["relevance_score"],
        best_rank=row["best_rank"],
        cross_engine_count=row["cross_engine_count"],
        observation_count=row["observation_count"],
        first_seen_at=row["first_seen_at"],
        last_seen_at=row["last_seen_at"],
    )


class RadarDB:
    """Async repository managing radar.db, FTS5 search, and longitudinal snapshots."""

    def __init__(self, db_path: Path | str) -> None:
        self.db_path = Path(db_path)
        self._conn: aiosqlite.Connection | None = None

    @property
    def conn(self) -> aiosqlite.Connection:
        """Return the active aiosqlite connection or raise if disconnected."""
        if self._conn is None:
            raise RuntimeError("RadarDB is not connected. Call connect() or use async with.")
        return self._conn

    async def __aenter__(self) -> RadarDB:
        await self.connect()
        return self

    async def __aexit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        await self.close()

    async def connect(self) -> None:
        """Open the SQLite database in WAL mode and apply the schema."""
        if self._conn is not None:
            return

        if str(self.db_path) != ":memory:":
            self.db_path.parent.mkdir(parents=True, exist_ok=True)

        conn = await aiosqlite.connect(self.db_path)
        conn.row_factory = aiosqlite.Row
        try:
            await conn.execute("PRAGMA journal_mode = WAL;")
            await conn.execute("PRAGMA foreign_keys = ON;")
            await conn.execute("PRAGMA synchronous = NORMAL;")
            await conn.execute("PRAGMA busy_timeout = 5000;")

            schema_sql = get_schema_sql_text()
            await conn.executescript(schema_sql)

            async with conn.execute("PRAGMA user_version;") as cur:
                row = await cur.fetchone()
                version = int(row[0]) if row is not None else 0
            if version == 0:
                await conn.execute(f"PRAGMA user_version = {SCHEMA_VERSION};")
            await conn.commit()
        except Exception:
            await conn.close()
            raise

        self._conn = conn

    async def close(self) -> None:
        """Close the underlying SQLite connection."""
        if self._conn is not None:
            await self._conn.close()
            self._conn = None

    async def _upsert_query_in_tx(self, item: IncomingQuery) -> StoredQuery:
        norm = normalize_phrase(item.raw_phrase)
        if not norm:
            raise ValueError(f"Query normalizes to empty string: {item.raw_phrase!r}")

        observed_iso = _to_utc_iso(item.observed_at)
        display = " ".join(item.raw_phrase.split())
        engine = str(item.source_engine)

        await self.conn.execute(
            """
            INSERT INTO queries (
                normalized_phrase,
                display_phrase,
                source_engine,
                relevance_score,
                best_rank,
                cross_engine_count,
                observation_count,
                first_seen_at,
                last_seen_at
            ) VALUES (?, ?, ?, ?, ?, 1, 1, ?, ?)
            ON CONFLICT(normalized_phrase) DO UPDATE SET
                first_seen_at = MIN(queries.first_seen_at, excluded.first_seen_at),
                last_seen_at  = MAX(queries.last_seen_at, excluded.last_seen_at),
                observation_count = queries.observation_count + 1,
                display_phrase = CASE
                    WHEN excluded.relevance_score IS NOT NULL
                         AND (queries.relevance_score IS NULL OR excluded.relevance_score > queries.relevance_score)
                    THEN excluded.display_phrase
                    ELSE queries.display_phrase
                END,
                source_engine = CASE
                    WHEN excluded.relevance_score IS NOT NULL
                         AND (queries.relevance_score IS NULL OR excluded.relevance_score > queries.relevance_score)
                    THEN excluded.source_engine
                    ELSE queries.source_engine
                END,
                relevance_score = CASE
                    WHEN excluded.relevance_score IS NOT NULL
                         AND (queries.relevance_score IS NULL OR excluded.relevance_score > queries.relevance_score)
                    THEN excluded.relevance_score
                    ELSE queries.relevance_score
                END,
                best_rank = CASE
                    WHEN queries.best_rank IS NULL THEN excluded.best_rank
                    WHEN excluded.best_rank IS NULL THEN queries.best_rank
                    ELSE MIN(queries.best_rank, excluded.best_rank)
                END
            """,
            (
                norm,
                display,
                engine,
                item.relevance_score,
                item.rank_position,
                observed_iso,
                observed_iso,
            ),
        )

        async with self.conn.execute(
            "SELECT id FROM queries WHERE normalized_phrase = ?",
            (norm,),
        ) as cur:
            row = await cur.fetchone()
            assert row is not None
            query_id = int(row["id"])

        await self.conn.execute(
            """
            INSERT INTO query_observations (
                query_id,
                source_engine,
                seed_query,
                modifier,
                rank_position,
                relevance_score,
                reference_url,
                observed_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                query_id,
                engine,
                item.seed_query,
                item.modifier,
                item.rank_position,
                item.relevance_score,
                item.reference_url,
                observed_iso,
            ),
        )

        await self.conn.execute(
            """
            UPDATE queries
               SET cross_engine_count = (
                   SELECT COUNT(DISTINCT source_engine)
                     FROM query_observations
                    WHERE query_id = ?
               )
             WHERE id = ?
            """,
            (query_id, query_id),
        )

        stored = await self.get_query(query_id)
        assert stored is not None
        return stored

    async def upsert_query(self, item: IncomingQuery) -> StoredQuery:
        """Normalize, upsert a query observation, and commit."""
        stored = await self._upsert_query_in_tx(item)
        await self.conn.commit()
        return stored

    async def upsert_queries(self, items: Sequence[IncomingQuery]) -> list[StoredQuery]:
        """Batch-upsert query observations in a single transaction."""
        results: list[StoredQuery] = []
        for item in items:
            results.append(await self._upsert_query_in_tx(item))
        await self.conn.commit()
        return results

    async def get_query(self, query_id: int) -> StoredQuery | None:
        """Fetch a stored query by primary key."""
        async with self.conn.execute(
            "SELECT * FROM queries WHERE id = ?",
            (query_id,),
        ) as cur:
            row = await cur.fetchone()
        return _row_to_stored_query(row) if row is not None else None

    async def get_query_by_normalized(self, normalized_phrase: str) -> StoredQuery | None:
        """Fetch a stored query by its normalized phrase."""
        async with self.conn.execute(
            "SELECT * FROM queries WHERE normalized_phrase = ?",
            (normalized_phrase,),
        ) as cur:
            row = await cur.fetchone()
        return _row_to_stored_query(row) if row is not None else None

    async def list_canonical_queries(self, limit: int | None = None) -> list[StoredQuery]:
        """List queries that have not been merged into another canonical query."""
        sql = "SELECT * FROM queries WHERE canonical_id IS NULL ORDER BY id ASC"
        params: tuple[Any, ...] = ()
        if limit is not None:
            sql += " LIMIT ?"
            params = (limit,)
        async with self.conn.execute(sql, params) as cur:
            rows = await cur.fetchall()
        return [_row_to_stored_query(row) for row in rows]

    async def search_porter(
        self, query_text: str, limit: int = 50
    ) -> list[tuple[StoredQuery, float]]:
        """Search queries via FTS5 porter unicode61 ordered by BM25 rank."""
        fts_query = sanitize_fts_porter_query(query_text)
        if fts_query is None:
            return []
        async with self.conn.execute(
            """
            SELECT q.*, bm25(queries_fts_porter) AS bm25_score
              FROM queries_fts_porter
              JOIN queries q ON q.id = queries_fts_porter.rowid
             WHERE queries_fts_porter MATCH ?
             ORDER BY bm25_score ASC
             LIMIT ?
            """,
            (fts_query, limit),
        ) as cur:
            rows = await cur.fetchall()
        return [(_row_to_stored_query(row), float(row["bm25_score"])) for row in rows]

    async def search_trigram(
        self, query_text: str, limit: int = 50
    ) -> list[tuple[StoredQuery, float]]:
        """Search queries via FTS5 trigram substring index ordered by BM25 rank."""
        fts_query = sanitize_fts_trigram_query(query_text)
        if fts_query is None:
            return []
        async with self.conn.execute(
            """
            SELECT q.*, bm25(queries_fts_trigram) AS bm25_score
              FROM queries_fts_trigram
              JOIN queries q ON q.id = queries_fts_trigram.rowid
             WHERE queries_fts_trigram MATCH ?
             ORDER BY bm25_score ASC
             LIMIT ?
            """,
            (fts_query, limit),
        ) as cur:
            rows = await cur.fetchall()
        return [(_row_to_stored_query(row), float(row["bm25_score"])) for row in rows]

    async def mark_duplicate(
        self, duplicate_id: int, canonical_id: int, similarity: float
    ) -> None:
        """Point a duplicate query (and any of its existing children) to canonical_id."""
        if duplicate_id == canonical_id:
            raise ValueError("duplicate_id and canonical_id must differ")

        await self.conn.execute(
            """
            UPDATE queries
               SET canonical_id = ?, dedup_similarity = ?
             WHERE id = ?
            """,
            (canonical_id, similarity, duplicate_id),
        )
        # Flatten any transitive children so canonical_id always points to a root.
        await self.conn.execute(
            """
            UPDATE queries
               SET canonical_id = ?
             WHERE canonical_id = ?
            """,
            (canonical_id, duplicate_id),
        )
        await self.conn.commit()

    async def update_normalized_phrase(
        self, query_id: int, new_normalized_phrase: str
    ) -> None:
        """Update a query's normalized phrase (fires FTS5 UPDATE triggers)."""
        norm = normalize_phrase(new_normalized_phrase)
        if not norm:
            raise ValueError("new_normalized_phrase cannot be empty")
        await self.conn.execute(
            "UPDATE queries SET normalized_phrase = ? WHERE id = ?",
            (norm, query_id),
        )
        await self.conn.commit()

    async def delete_query(self, query_id: int) -> None:
        """Delete a query row (fires FTS5 DELETE triggers)."""
        await self.conn.execute("DELETE FROM queries WHERE id = ?", (query_id,))
        await self.conn.commit()

    async def upsert_trend_snapshot(self, snapshot: TrendSnapshot) -> int:
        """Insert or update a time-series snapshot for Trends RSS or Wikimedia."""
        captured_iso = _to_utc_iso(snapshot.captured_at)
        await self.conn.execute(
            """
            INSERT INTO trend_snapshots (
                source,
                entity_key,
                geo,
                bucket_date,
                metric_value,
                metric_label,
                reference_url,
                query_id,
                captured_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(source, entity_key, geo, bucket_date) DO UPDATE SET
                metric_value  = MAX(trend_snapshots.metric_value, excluded.metric_value),
                metric_label  = COALESCE(excluded.metric_label, trend_snapshots.metric_label),
                reference_url = COALESCE(excluded.reference_url, trend_snapshots.reference_url),
                query_id      = COALESCE(excluded.query_id, trend_snapshots.query_id),
                captured_at   = excluded.captured_at
            """,
            (
                snapshot.source,
                snapshot.entity_key,
                snapshot.geo,
                snapshot.bucket_date,
                snapshot.metric_value,
                snapshot.metric_label,
                snapshot.reference_url,
                snapshot.query_id,
                captured_iso,
            ),
        )
        async with self.conn.execute(
            """
            SELECT id
              FROM trend_snapshots
             WHERE source = ? AND entity_key = ? AND geo = ? AND bucket_date = ?
            """,
            (snapshot.source, snapshot.entity_key, snapshot.geo, snapshot.bucket_date),
        ) as cur:
            row = await cur.fetchone()
        await self.conn.commit()
        assert row is not None
        return int(row["id"])

    async def upsert_intent_classification(
        self, classification: IntentClassification
    ) -> int:
        """Insert or update a local LLM intent classification for a query."""
        classified_iso = _to_utc_iso(classification.classified_at)
        await self.conn.execute(
            """
            INSERT INTO intent_classifications (
                query_id,
                canonical_topic,
                intent_bucket,
                angle_score,
                rationale,
                model_name,
                prompt_version,
                classified_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(query_id, model_name, prompt_version) DO UPDATE SET
                canonical_topic = excluded.canonical_topic,
                intent_bucket   = excluded.intent_bucket,
                angle_score     = excluded.angle_score,
                rationale       = excluded.rationale,
                classified_at   = excluded.classified_at
            """,
            (
                classification.query_id,
                classification.canonical_topic,
                str(classification.intent_bucket),
                classification.angle_score,
                classification.rationale,
                classification.model_name,
                classification.prompt_version,
                classified_iso,
            ),
        )
        async with self.conn.execute(
            """
            SELECT id
              FROM intent_classifications
             WHERE query_id = ? AND model_name = ? AND prompt_version = ?
            """,
            (
                classification.query_id,
                classification.model_name,
                classification.prompt_version,
            ),
        ) as cur:
            row = await cur.fetchone()
        await self.conn.commit()
        assert row is not None
        return int(row["id"])

    async def list_unclassified_canonical_queries(
        self,
        *,
        model_name: str,
        prompt_version: str,
        limit: int | None = None,
        seed_filter: str | None = None,
    ) -> list[StoredQuery]:
        """List canonical queries not yet classified for (model_name, prompt_version)."""
        sql = """
            SELECT q.*
              FROM queries q
             WHERE q.canonical_id IS NULL
               AND NOT EXISTS (
                   SELECT 1
                     FROM intent_classifications ic
                    WHERE ic.query_id = q.id
                      AND ic.model_name = ?
                      AND ic.prompt_version = ?
               )
        """
        params: list[Any] = [model_name, prompt_version]
        if seed_filter is not None and seed_filter.strip():
            sql += """
               AND EXISTS (
                   SELECT 1
                     FROM query_observations o
                    WHERE o.query_id = q.id
                      AND lower(o.seed_query) = lower(?)
               )
            """
            params.append(seed_filter.strip())

        sql += " ORDER BY q.cross_engine_count DESC, q.observation_count DESC, COALESCE(q.relevance_score, -1) DESC, q.id ASC"
        if limit is not None:
            fetch_limit = max(limit * 4, 250) if (seed_filter and seed_filter.strip()) else limit
            sql += " LIMIT ?"
            params.append(fetch_limit)

        async with self.conn.execute(sql, tuple(params)) as cur:
            rows = await cur.fetchall()
        results = [_row_to_stored_query(row) for row in rows]
        if seed_filter is not None and seed_filter.strip():
            results = [q for q, _rel, _score in rank_queries_for_seed(results, seed=seed_filter)]
        if limit is not None:
            return results[:limit]
        return results

    async def list_seed_canonical_queries(
        self,
        *,
        seed_filter: str | None = None,
        limit: int = 100,
    ) -> list[StoredQuery]:
        """List canonical queries ranked by seed alignment, cross-engine breadth, and observations."""
        sql = "SELECT q.* FROM queries q WHERE q.canonical_id IS NULL"
        params: list[Any] = []
        if seed_filter is not None and seed_filter.strip():
            sql += """
               AND EXISTS (
                   SELECT 1
                     FROM query_observations o
                    WHERE o.query_id = q.id
                      AND lower(o.seed_query) = lower(?)
               )
            """
            params.append(seed_filter.strip())

        fetch_limit = max(limit * 4, 250) if (seed_filter and seed_filter.strip()) else limit
        sql += """
            ORDER BY q.cross_engine_count DESC,
                     q.observation_count DESC,
                     COALESCE(q.relevance_score, -1) DESC,
                     q.id ASC
            LIMIT ?
        """
        params.append(fetch_limit)

        async with self.conn.execute(sql, tuple(params)) as cur:
            rows = await cur.fetchall()
        results = [_row_to_stored_query(row) for row in rows]
        if seed_filter is not None and seed_filter.strip():
            results = [q for q, _rel, _score in rank_queries_for_seed(results, seed=seed_filter)]
        return results[:limit]

    async def get_seed_engine_counts(
        self,
        *,
        seed_filter: str | None = None,
    ) -> dict[str, int]:
        """Return observation counts per source_engine for a seed (or all observations)."""
        sql = "SELECT source_engine, COUNT(*) AS cnt FROM query_observations"
        params: tuple[Any, ...] = ()
        if seed_filter is not None and seed_filter.strip():
            sql += " WHERE lower(seed_query) = lower(?) OR (source_engine = 'trends_rss' AND seed_query IS NULL)"
            params = (seed_filter.strip(),)
        sql += " GROUP BY source_engine ORDER BY cnt DESC"

        counts: dict[str, int] = {}
        async with self.conn.execute(sql, params) as cur:
            for row in await cur.fetchall():
                counts[str(row["source_engine"])] = int(row["cnt"])
        return counts

    async def list_classified_brief_rows(
        self,
        *,
        seed_filter: str | None = None,
        limit: int = 100,
    ) -> list[dict[str, Any]]:
        """Fetch classified canonical queries with commodity_definition auto-deprioritized last."""
        sql = """
            SELECT q.id AS query_id,
                   q.display_phrase,
                   q.normalized_phrase,
                   q.source_engine,
                   q.relevance_score,
                   q.best_rank,
                   q.cross_engine_count,
                   q.observation_count,
                   q.first_seen_at,
                   q.last_seen_at,
                   ic.canonical_topic,
                   ic.intent_bucket,
                   ic.angle_score,
                   ic.rationale,
                   ic.model_name,
                   ic.prompt_version,
                   ic.classified_at
              FROM queries q
              JOIN intent_classifications ic
                ON ic.id = (
                    SELECT ic2.id
                      FROM intent_classifications ic2
                     WHERE ic2.query_id = q.id
                     ORDER BY ic2.id DESC
                     LIMIT 1
                )
             WHERE q.canonical_id IS NULL
        """
        params: list[Any] = []
        if seed_filter is not None and seed_filter.strip():
            sql += """
               AND EXISTS (
                   SELECT 1
                     FROM query_observations o
                    WHERE o.query_id = q.id
                      AND lower(o.seed_query) = lower(?)
               )
            """
            params.append(seed_filter.strip())

        sql += """
            ORDER BY CASE WHEN ic.intent_bucket = 'commodity_definition' THEN 1 ELSE 0 END ASC,
                     ic.angle_score DESC,
                     q.cross_engine_count DESC,
                     COALESCE(q.relevance_score, -1) DESC,
                     q.id ASC
            LIMIT ?
        """
        params.append(limit)

        async with self.conn.execute(sql, tuple(params)) as cur:
            rows = await cur.fetchall()
        return [dict(row) for row in rows]

    async def get_status_summary(self) -> dict[str, Any]:
        """Return aggregate counts across radar.db tables."""
        async def _count(sql: str) -> int:
            async with self.conn.execute(sql) as cur:
                row = await cur.fetchone()
            return int(row[0]) if row is not None else 0

        by_bucket: dict[str, int] = {}
        async with self.conn.execute(
            """
            SELECT intent_bucket, COUNT(*) AS cnt
              FROM intent_classifications
             GROUP BY intent_bucket
             ORDER BY cnt DESC
            """
        ) as cur:
            for row in await cur.fetchall():
                by_bucket[str(row["intent_bucket"])] = int(row["cnt"])

        by_engine: dict[str, int] = {}
        async with self.conn.execute(
            """
            SELECT source_engine, COUNT(*) AS cnt
              FROM query_observations
             GROUP BY source_engine
             ORDER BY cnt DESC
            """
        ) as cur:
            for row in await cur.fetchall():
                by_engine[str(row["source_engine"])] = int(row["cnt"])

        return {
            "total_queries": await _count("SELECT COUNT(*) FROM queries"),
            "canonical_queries": await _count(
                "SELECT COUNT(*) FROM queries WHERE canonical_id IS NULL"
            ),
            "merged_duplicates": await _count(
                "SELECT COUNT(*) FROM queries WHERE canonical_id IS NOT NULL"
            ),
            "observations": await _count("SELECT COUNT(*) FROM query_observations"),
            "trend_snapshots": await _count("SELECT COUNT(*) FROM trend_snapshots"),
            "classified_queries": await _count(
                "SELECT COUNT(DISTINCT query_id) FROM intent_classifications"
            ),
            "http_cache_entries": await _count("SELECT COUNT(*) FROM http_cache"),
            "by_bucket": by_bucket,
            "by_engine": by_engine,
        }

    async def check_fts_integrity(self) -> bool:
        """Verify both external-content FTS5 virtual tables match the queries table."""
        await self.conn.execute(
            "INSERT INTO queries_fts_porter(queries_fts_porter) VALUES('integrity-check')"
        )
        await self.conn.execute(
            "INSERT INTO queries_fts_trigram(queries_fts_trigram) VALUES('integrity-check')"
        )
        return True
