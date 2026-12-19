# AGENTS.md — WildeWire Workspace Rules

## 1. Project Mission
WildeWire is a free, open-source, local-first Python CLI (and optional MCP server) for search intent discovery and editorial SEO. It is built for independent writers and investigative journalists to uncover buyer regret, switching friction, and emerging search spikes without paid SaaS subscriptions.

## 2. Hard Legal & Technical Guardrails (NON-NEGOTIABLE)
- **Zero Paid Core:** The core pipeline must execute at $0 with zero required API keys.
- **DMCA §1201 Compliance:** NEVER write, import, or suggest Google SearchGuard bypasses, CAPTCHA solvers, TLS-fingerprint spoofers, or patched stealth-browser scrapers (no Patchright, nodriver, or curl_cffi SERP scrapers).
- **No Dead Endpoints:** NEVER use `pytrends` (archived April 2025), Bing `osjson.aspx` (HTTP 204), Google Custom Search JSON API (shutting down Jan 1, 2027), or unauthenticated Reddit `.json` / `.rss` endpoints (terminated in 2026).
- **No Heavy Infrastructure:** Single local Python package. No Docker, Postgres, Redis, or external daemons.
- **Data Minimization:** Persist only search phrases, integer relevance scores, timestamps, URLs, and derived intent labels. Never store bulk copyrighted article text or PII.

## 3. Tier 0 Data Collectors (`wildewire/collectors/`)
- **Google & YouTube Autocomplete:** Use `https://suggestqueries.google.com/complete/search` with `client=chrome` (`ds=web` and `ds=yt`) to capture `google:suggestrelevance` integer scores.
- **Bing Autocomplete:** Use `https://api.bing.com/qsonhs.aspx` with explicit market parameters (`mkt=en-US`).
- **Google Trends RSS:** Poll `https://trends.google.com/trending/rss?geo=US` using stdlib XML or `trendspyg`.
- **Wikimedia Pageviews:** Use the Wikimedia AQS REST API filtered strictly to `agent=user`. Reject requests unless a compliant contact `User-Agent` header is configured.
- **Hacker News Algolia:** Use `https://hn.algolia.com/api/v1/search` and `/search_by_date` filtering `ask_hn` and comments.

## 4. Networking, Caching & Politeness (`wildewire/net/`)
- Use `httpx.AsyncClient` wrapped with per-host `aiolimiter.AsyncLimiter` buckets and `asyncio.Semaphore` concurrency caps:
  - `suggestqueries.google.com`: max 1.5 req/sec, max 2 concurrent.
  - `api.bing.com`: max 2.0 req/sec, max 2 concurrent.
  - `wikimedia.org`: max 1.5 req/sec, max 3 concurrent.
  - `hn.algolia.com`: max 2.0 req/sec, max 3 concurrent.
- Implement persistent disk caching (`hishel` or SQLite cache table) with source TTLs: Trends RSS (15m), Wikimedia (24h), Autocomplete (7d).
- Enforce exponential backoff on HTTP 429/503 and a 3-strike per-host circuit breaker.

## 5. Local Storage & Deduplication (`wildewire/storage/`)
- Single portable SQLite database (`radar.db`) in WAL mode via `aiosqlite`.
- Normalize all incoming queries (Unicode NFKC, lowercase, whitespace collapse) and track `first_seen_at`, `last_seen_at`, `source_engine`, `relevance_score`, and `cross_engine_count`.
- Maintain two external-content FTS5 virtual tables (`porter unicode61` and `trigram`) for fast candidate retrieval.
- Run two-stage hybrid deduplication: FTS5 candidate retrieval followed by `rapidfuzz.fuzz.token_sort_ratio` (threshold 88-92) to merge near-duplicates under the highest-scoring canonical phrase.

## 6. Local LLM Triage (`wildewire/llm/`)
- Target local `llama-server` running `Qwen3-8B` (`Q4_K_M`) on an RTX 5060 Ti 16GB.
- **CRITICAL:** Always disable thinking mode (`enable_thinking: false` or `/no_think`) for JSON-schema / GBNF batches so grammar enforcement does not silently fail.
- **CRITICAL:** Never use greedy decoding (`temperature=0`). Use `temperature=0.7`, `top_p=0.8`, `top_k=20`, and mild `presence_penalty` (0.2-0.5).
- Batch 25-40 deduplicated queries per request. Validate all outputs with Pydantic (`json_repair` fallback) into five editorial buckets:
  1. `buyer_regret_friction`
  2. `unanswered_how_to`
  3. `switching_comparison`
  4. `emerging_story_spike`
  5. `commodity_definition` (auto-deprioritized)

## 7. Optional BYOK Plugin Stubs (`wildewire/plugins/`)
- Define clean abstract base classes (`VolumeProvider`, `SerpProvider`) so users can optionally plug in DataForSEO or SerpApi keys later without touching the $0 core.

## 8. Agent Collaboration Protocol
- Read `docs/` before proposing any code.
- Always present an implementation plan and file tree for review before creating or modifying Python modules.
- Build incrementally: Storage + Net first, Collectors + Tests second, LLM Triage + CLI third.