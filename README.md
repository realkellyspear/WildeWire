# WildeWire

A free, open-source, local-first Python CLI for search intent discovery and editorial SEO.

## Core Architecture
- **$0 Tier 0 Core:** Harvests search intent and discourse signals using public endpoints (Google/YouTube Suggest, Bing Suggest, Google Trends RSS, Wikimedia Pageviews REST API, and Hacker News Algolia).
- **Local Storage:** Single portable WAL-mode SQLite database (`radar.db`) with external-content FTS5 (`porter unicode61` + `trigram`) and RapidFuzz hybrid deduplication.
- **Local LLM Triage:** Offline intent classification via `llama-server` (`Qwen3-8B` `Q4_K_M`, thinking mode disabled).
- **Optional BYOK Layer:** Clean `VolumeProvider` and `SerpProvider` interfaces kept strictly separate from the zero-cost core.

## Compliance Boundaries
- Ships zero SearchGuard workarounds, CAPTCHA solvers, TLS-fingerprint spoofers, or stealth-browser scrapers.
- Enforces per-host rate limits, concurrency caps, persistent SQLite caching, and a compliant contact `User-Agent` requirement for Wikimedia.
- Intended strictly for individual editorial and investigative research; unofficial autocomplete endpoints carry no SLA and should never be abused at scale.
