<img width="1280" height="640" alt="wildewire_social_preview_bl" src="https://github.com/user-attachments/assets/e0416411-5a14-45e1-8e6f-c26da5836c12" />

# WildeWire

A free, open-source, local-first desktop app and Python CLI for search intent discovery and editorial SEO. Built for independent writers and investigative journalists who want real search signals without paid SaaS subscriptions.

## Quick Start

### Desktop App (Windows)
Run the standalone `WildeWire.exe` from the latest GitHub Release, or launch from source after installing:

```bash
pip install -e ".[gui]"
wildewire-gui
```

### CLI
Run a one-shot scan, deduplication, optional local AI triage, and Markdown brief generation:

```bash
wildewire snipe "your topic"
wildewire snipe "your topic" --no-llm
```

Other subcommands include `scan`, `dedup`, `triage`, `report`, and `status`.

## Zero-Cost Live Search Sources
- **Google & YouTube Suggest:** Captures live autocomplete phrases and relevance scores when provided.
- **Bing Suggest:** Queries Microsoft Bing market-scoped autocomplete (`mkt=en-US`).
- **Google Trends RSS:** Tracks current trending topic feeds.
- **Wikimedia Pageviews:** Pulls human-only (`agent=user`) Wikipedia pageview snapshots using a compliant contact `User-Agent`.
- **Hacker News Algolia:** Surfaces relevant `story` and `ask_hn` titles, scores, timestamps, and reference URLs.

## Local Storage & Exports
- Stores signals locally in a single portable WAL-mode SQLite database (`radar.db`) with external-content FTS5 tables (`porter unicode61` + `trigram`) and RapidFuzz hybrid deduplication.
- Exports finished briefs as self-contained **HTML**, **Markdown (`.md`)**, or **CSV (`.csv`)**.
- Supports sortable columns, plain-English source labels, right-click copy/paste, and an in-app Help guide.

## Optional Local AI Triage
- Works out of the box in **Live Search** mode with zero AI server required.
- Optionally connect any local OpenAI-compatible server in the in-app Local AI Settings modal (or toggle between **Live Search** and **Live Search + AI** from the header):
  - **GHoSt Terminal:** `http://127.0.0.1:5555/v1` (default)
  - **llama.cpp:** `http://127.0.0.1:8080/v1`
  - **LM Studio:** `http://127.0.0.1:1234/v1`
  - **Ollama:** `http://127.0.0.1:11434/v1`
  - **KoboldCPP:** `http://127.0.0.1:5001/v1`
- Optional BYOK provider interfaces (`VolumeProvider`, `SerpProvider`) stay strictly decoupled from the $0 core.

## Compliance Boundaries
- Zero paid core API keys required.
- Ships zero SearchGuard workarounds, CAPTCHA solvers, TLS-fingerprint spoofers, or stealth-browser scrapers.
- Enforces per-host rate limits, concurrency caps, persistent SQLite caching, exponential backoff, and a 3-strike circuit breaker.
- Intended strictly for individual editorial and investigative research; unofficial autocomplete endpoints carry no SLA and should never be abused at scale.

## License
MIT — see [LICENSE](LICENSE).
