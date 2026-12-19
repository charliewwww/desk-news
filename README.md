# DESK

> A zero-dependency, local-first bilingual (`EN / 繁體中文`) magazine news front page built with Python's standard library.

![Python](https://img.shields.io/badge/Python-3.12-3776AB?logo=python&logoColor=white)
![Dependencies](https://img.shields.io/badge/External_Dependencies-0-2EA043)
![Bilingual](https://img.shields.io/badge/UI-English_%2F_%E7%B9%81%E9%AB%94%E4%B8%AD%E6%96%87-E00000)
![License](https://img.shields.io/badge/License-MIT-blue)

**DESK** turns curated RSS feeds into a calm, print-inspired local front page (`http://127.0.0.1:4173`) — crisp white canvas, black editorial typography, a single `#e00000` accent bar, deterministic regional ranking, and instant English / Traditional Chinese switching with zero third-party packages to install.

---

## Why DESK?

- **Zero external dependencies:** Pure Python 3 standard library (`http.server`, `urllib`, `xml.etree`, `json`, `re`, `hashlib`). No `pip install`, no bundler, no frontend framework overhead.
- **Deterministic regional & topic ranking (`rank.py`):**
  - Enforces clean section quotas (5 Technology & AI, 3 Business, 3 Science, 3 Sports, 1 Other) with overflow borrowing when a section is light.
  - Prioritizes Hong Kong, Singapore, US, and China relevance while reserving diversity slots for global stories — carefully avoiding false positives (stripping publisher names like *"South China Morning Post"* before matching `"China"`, and distinguishing `"US$"` or lowercase `"us"` from `"U.S."` / `"USA"`).
- **Bilingual plain-language schema (`EN / 繁中`):**
  - Cards separate raw RSS titles from concise plain-language headlines (`plain` / `plain_zh`), a single *"why it matters"* sentence (`why` / `why_zh`), grounded comparative figures (`compare`), and bullet facts (`facts` / `facts_zh`).
  - Instant masthead toggle persisted in `localStorage` (`desk-lang`), keeping publisher names and original article links authentic.
- **Newsroom-respecting & offline-ready:**
  - Never stores or scrapes full article bodies — every `/story/<id>` detail view links directly to the original publisher in a new tab.
  - High-resolution image caching (`ichef.bbci.co.uk` 2048px upgrades, logo/tracking-pixel filtering, SHA-256 normalized URL IDs stripping `utm_*` and `fbclid`). Already-fetched editions load completely offline.

---

## Data Flow

```mermaid
flowchart LR
    FEEDS["site/data/feeds.json<br/>Curated RSS Sources"] --> REFRESH["refresh.py<br/>Normalize URLs · Dedup · Cache Images"]
    REFRESH --> JSON["site/data/stories.json<br/>Preserves Enriched Fields on Re-fetch"]
    ENRICH["Optional LLM / Local Agent Pass<br/>Fills plain, why, compare, facts (EN + 繁中)"] -.-> JSON
    JSON --> RANK["rank.py<br/>Topic Quotas · Geo-Affinity · Diversity Slot"]
    RANK --> SERVE["serve.py (127.0.0.1:4173)<br/>Live HTML Render · Instant EN / 繁中 Toggle"]
```

---

## Quick Start

### 1. Preview Instantly (No Network Required)

Copy the sample fixture to `site/data/stories.json` and start the local server:

```bash
cd site
cp data/stories.example.json data/stories.json   # Windows PowerShell: Copy-Item data\stories.example.json data\stories.json
python3 serve.py                                 # Windows: py -3 serve.py  (or run serve.cmd / open-desk.cmd)
```

Open **`http://127.0.0.1:4173`** and try the **EN / 繁中** button in the masthead.

### 2. Fetch Live RSS Stories

```bash
cd site
python3 refresh.py                               # Windows: py -3 refresh.py (or refresh.cmd)
```

`serve.py` reads `site/data/stories.json` on every request, so refreshing feeds never requires restarting the server.

### 3. Run Deterministic Ranking Checks

```bash
cd site
python3 rank.py                                  # Prints: rank checks ok
```

---

## Optional LLM Enrichment Contract

`refresh.py` intentionally preserves any previously enriched fields whenever a story URL reappears, so you can attach any local model (e.g., Ollama / vLLM) or scheduled script to enrich front-page entries in `site/data/stories.json`:

| Field | Purpose |
| --- | --- |
| `plain` / `plain_zh` | Short, plain-language active-voice headline |
| `why` / `why_zh` | One sentence explaining why the story matters |
| `compare` | Grounded figures stated in the source: `[{"value", "label", "value_zh", "label_zh"}]` |
| `facts` / `facts_zh` | Concise bullet points displayed on `/story/<id>` |

When enriched fields are empty, the front page falls back cleanly to the original RSS title and description so cards are never blank.

---

## Project Layout

```text
site/
├── serve.py                 # Local HTTP server (127.0.0.1:4173), builds HTML per request
├── refresh.py               # RSS fetcher, URL normalizer, merge logic & image cacher
├── rank.py                  # Topic quota & geo-affinity ranker + built-in assertions
├── assets/site.css          # Magazine layout, masthead, cards, <=800px single-column stack
├── data/
│   ├── feeds.json           # Curated tech, business, science, sports & general feeds
│   └── stories.example.json # Synthetic bilingual sample fixture
├── open-desk.cmd            # Windows launcher (starts server if free & opens browser)
├── serve.cmd                # Windows foreground server helper
└── refresh.cmd              # Windows feed refresh helper
```

## License

MIT — see [LICENSE](LICENSE).
