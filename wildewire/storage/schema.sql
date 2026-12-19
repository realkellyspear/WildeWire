-- WildeWire radar.db schema (PRAGMA user_version = 1)

-- 1. Core deduplicated & longitudinal search phrase table
CREATE TABLE IF NOT EXISTS queries (
    id                 INTEGER PRIMARY KEY,
    normalized_phrase  TEXT    NOT NULL UNIQUE,
    display_phrase     TEXT    NOT NULL,
    canonical_id       INTEGER REFERENCES queries(id) ON DELETE SET NULL,
    dedup_similarity   REAL    CHECK (dedup_similarity IS NULL OR (dedup_similarity >= 0.0 AND dedup_similarity <= 100.0)),
    source_engine      TEXT    NOT NULL,
    relevance_score    INTEGER,
    best_rank          INTEGER,
    cross_engine_count INTEGER NOT NULL DEFAULT 1,
    observation_count  INTEGER NOT NULL DEFAULT 1,
    first_seen_at      TEXT    NOT NULL,
    last_seen_at       TEXT    NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_queries_canonical  ON queries(canonical_id);
CREATE INDEX IF NOT EXISTS idx_queries_first_seen ON queries(first_seen_at);
CREATE INDEX IF NOT EXISTS idx_queries_last_seen  ON queries(last_seen_at);
CREATE INDEX IF NOT EXISTS idx_queries_relevance  ON queries(relevance_score DESC);

-- 2. External-content FTS5 virtual tables (zero redundant text storage)
CREATE VIRTUAL TABLE IF NOT EXISTS queries_fts_porter USING fts5(
    normalized_phrase,
    content='queries',
    content_rowid='id',
    tokenize='porter unicode61'
);

CREATE VIRTUAL TABLE IF NOT EXISTS queries_fts_trigram USING fts5(
    normalized_phrase,
    content='queries',
    content_rowid='id',
    tokenize='trigram'
);

-- 3. Synchronization triggers for both external-content FTS5 tables
--    UPDATE trigger is scoped strictly to normalized_phrase so routine
--    last_seen_at / relevance_score / canonical_id updates never churn FTS5.
CREATE TRIGGER IF NOT EXISTS trg_queries_ai_fts
AFTER INSERT ON queries
BEGIN
    INSERT INTO queries_fts_porter(rowid, normalized_phrase)
    VALUES (new.id, new.normalized_phrase);

    INSERT INTO queries_fts_trigram(rowid, normalized_phrase)
    VALUES (new.id, new.normalized_phrase);
END;

CREATE TRIGGER IF NOT EXISTS trg_queries_ad_fts
AFTER DELETE ON queries
BEGIN
    INSERT INTO queries_fts_porter(queries_fts_porter, rowid, normalized_phrase)
    VALUES ('delete', old.id, old.normalized_phrase);

    INSERT INTO queries_fts_trigram(queries_fts_trigram, rowid, normalized_phrase)
    VALUES ('delete', old.id, old.normalized_phrase);
END;

CREATE TRIGGER IF NOT EXISTS trg_queries_au_fts
AFTER UPDATE OF normalized_phrase ON queries
WHEN old.normalized_phrase IS NOT new.normalized_phrase
BEGIN
    INSERT INTO queries_fts_porter(queries_fts_porter, rowid, normalized_phrase)
    VALUES ('delete', old.id, old.normalized_phrase);
    INSERT INTO queries_fts_porter(rowid, normalized_phrase)
    VALUES (new.id, new.normalized_phrase);

    INSERT INTO queries_fts_trigram(queries_fts_trigram, rowid, normalized_phrase)
    VALUES ('delete', old.id, old.normalized_phrase);
    INSERT INTO queries_fts_trigram(rowid, normalized_phrase)
    VALUES (new.id, new.normalized_phrase);
END;

-- 4. Per-engine longitudinal provenance
CREATE TABLE IF NOT EXISTS query_observations (
    id              INTEGER PRIMARY KEY,
    query_id        INTEGER NOT NULL REFERENCES queries(id) ON DELETE CASCADE,
    source_engine   TEXT    NOT NULL,
    seed_query      TEXT,
    modifier        TEXT,
    rank_position   INTEGER,
    relevance_score INTEGER,
    reference_url   TEXT,
    observed_at     TEXT    NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_obs_query_engine ON query_observations(query_id, source_engine);
CREATE INDEX IF NOT EXISTS idx_obs_observed_at  ON query_observations(observed_at);

-- 5. Time-series velocity table for Google Trends RSS & Wikimedia AQS
CREATE TABLE IF NOT EXISTS trend_snapshots (
    id            INTEGER PRIMARY KEY,
    source        TEXT    NOT NULL,
    entity_key    TEXT    NOT NULL,
    geo           TEXT    NOT NULL DEFAULT 'US',
    bucket_date   TEXT    NOT NULL,
    metric_value  INTEGER NOT NULL,
    metric_label  TEXT,
    reference_url TEXT,
    query_id      INTEGER REFERENCES queries(id) ON DELETE SET NULL,
    captured_at   TEXT    NOT NULL,
    UNIQUE(source, entity_key, geo, bucket_date)
);

CREATE INDEX IF NOT EXISTS idx_trends_entity_date ON trend_snapshots(entity_key, bucket_date);

-- 6. Local Qwen3 editorial triage results
CREATE TABLE IF NOT EXISTS intent_classifications (
    id              INTEGER PRIMARY KEY,
    query_id        INTEGER NOT NULL REFERENCES queries(id) ON DELETE CASCADE,
    canonical_topic TEXT    NOT NULL,
    intent_bucket   TEXT    NOT NULL CHECK (
                        intent_bucket IN (
                            'buyer_regret_friction',
                            'unanswered_how_to',
                            'switching_comparison',
                            'emerging_story_spike',
                            'commodity_definition'
                        )
                    ),
    angle_score     INTEGER NOT NULL CHECK (angle_score BETWEEN 1 AND 5),
    rationale       TEXT    NOT NULL,
    model_name      TEXT    NOT NULL,
    prompt_version  TEXT    NOT NULL,
    classified_at   TEXT    NOT NULL,
    UNIQUE(query_id, model_name, prompt_version)
);

CREATE INDEX IF NOT EXISTS idx_intent_bucket_score ON intent_classifications(intent_bucket, angle_score DESC);

-- 7. Persistent SQLite HTTP response cache
CREATE TABLE IF NOT EXISTS http_cache (
    cache_key     TEXT    PRIMARY KEY,
    host          TEXT    NOT NULL,
    source_type   TEXT    NOT NULL,
    url           TEXT    NOT NULL,
    status_code   INTEGER NOT NULL,
    content_type  TEXT,
    etag          TEXT,
    last_modified TEXT,
    body          BLOB    NOT NULL,
    fetched_at    INTEGER NOT NULL,
    expires_at    INTEGER NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_http_cache_expires ON http_cache(expires_at);
CREATE INDEX IF NOT EXISTS idx_http_cache_host    ON http_cache(host);

-- 8. Optional BYOK enrichment facts (Tier 1 VolumeProvider / SerpProvider)
CREATE TABLE IF NOT EXISTS byok_enrichments (
    id                   INTEGER PRIMARY KEY,
    query_id             INTEGER NOT NULL REFERENCES queries(id) ON DELETE CASCADE,
    provider_name        TEXT    NOT NULL,
    monthly_volume       INTEGER,
    soft_target_count    INTEGER,
    title_mismatch_score REAL,
    has_ai_overview      INTEGER CHECK (has_ai_overview IN (0, 1)),
    stale_top3_flag      INTEGER CHECK (stale_top3_flag IN (0, 1)),
    fetched_at           TEXT    NOT NULL,
    expires_at           TEXT    NOT NULL,
    UNIQUE(query_id, provider_name)
);
