# DESK

> A zero-dependency, local-first bilingual (`EN / 繁體中文`) magazine news front page with cross-publisher clustering, time-decayed regional ranking, and a built-in local LLM editorial enricher — written entirely in Python's standard library.

[![CI](https://github.com/charliewwww/desk-news/actions/workflows/ci.yml/badge.svg)](https://github.com/charliewwww/desk-news/actions/workflows/ci.yml)
![Python](https://img.shields.io/badge/Python-3.11%2B-3776AB?logo=python&logoColor=white)
![Dependencies](https://img.shields.io/badge/External_Dependencies-0-2EA043)
![Bilingual](https://img.shields.io/badge/UI-English_%2F_%E7%B9%81%E9%AB%94%E4%B8%AD%E6%96%87-E00000)
![License](https://img.shields.io/badge/License-MIT-blue)

**[Try the Live Bilingual Demo →](https://charliewwww.github.io/desk-news/)** *(click `EN / 繁` in the masthead to switch languages, `▶ Listen` for audio summaries, or press `J/K/S/L`)*

**DESK** turns curated RSS feeds into a calm, print-inspired local front page (`http://127.0.0.1:4173`) — crisp white canvas, black editorial typography, a single `#e00000` accent bar, multi-source event clustering, parallel feed/image caching, and an optional zero-dependency local LLM enricher (`Ollama / vLLM / OpenAI-compatible`) with grounded-number & Traditional Chinese verification.

---

## Highlights

- **Zero external dependencies:** 100% Python 3 standard library (`http.server`, `urllib.request`, `concurrent.futures`, `xml.etree`, `struct`, `json`, `re`, `hashlib`). No `pip install`, no frontend bundler, zero package rot.
- **Editorial Ranking & Event Clustering (`site/rank.py`):**
  - **Cross-publisher deduplication:** Clusters multi-outlet coverage of the same breaking story within a 36-hour window into a single card and credits alternate outlets under *"Also covered by: ..."* (clickable on story pages).
  - **Time-decay + geo-affinity scoring:** Combines an exponential recency half-life (`36h`) with a Hong Kong / Singapore / US / China relevance boost so fresh regional news leads while stale multi-day items age off naturally.
  - **Diversity guardrails:** Soft publisher cap (max `2` cards per outlet per section) plus a reserved global story slot, while carefully stripping publisher names (*"South China Morning Post"* never triggers `"China"`) and distinguishing `"US$"` / lowercase `"us"` from `"U.S."` / `"USA"`.
- **Reasoning-Model-Safe Local LLM Enricher & Eval (`site/enrich.py`):**
  - Concurrent enrichment (`ThreadPoolExecutor`, `--workers`) against any local **Ollama**, **vLLM**, or **OpenAI-compatible** endpoint, stripping `<think>...</think>` reasoning blocks automatically (`qwen3.5`, `qwen2.5`, etc.).
  - **Anti-hallucination figure check + HK Traditional Chinese purity guard:** Drops any `compare[].value` figure absent from source text, detects leaked Simplified Chinese characters with an automatic single-pass correction retry, and ships a built-in `--eval` scorer.
- **Calm, Local-First Reading UX (`site/serve.py`, `site/assets/site.css`):**
  - Instant `EN / 繁` toggle, hands-free **Commute Audio Brief** (`▶ Listen` via browser Web Speech API in `en-US` / `zh-HK`), `localStorage` **Saved** bookmarks (`☆ / ★`) & subtle **Read** dimming, `J/K/Enter/S/L/Esc` keyboard navigation, in-page local **`↻ Refresh`** (`POST /api/refresh`), broadsheet `@media print` styling, and optional zero-coupling watchlist ticker tagging (`site/data/watchlist.json`).
- **Fast, Safe Systems Engineering (`site/refresh.py`, `site/serve.py`):**
  - Parallel RSS & image fetching, pure-stdlib binary image header sniffing (`PNG`, `GIF`, `WebP`, `JPEG SOF`), atomic file writes, strict `http://`/`https://` outbound link validation, HTML escaping, and static/archived site export (`--export-static --archive`).

---

## Architecture

```mermaid
flowchart LR
    FEEDS["site/data/feeds.json<br/>19 Curated RSS Sources"] --> REFRESH["refresh.py (Parallel)<br/>Normalize URLs · Dedup · Cache Images · Prune Stale"]
    REFRESH --> JSON["site/data/stories.json<br/>Atomic Writes · Preserves Enriched Fields"]
    JSON --> ENRICH["enrich.py (Parallel Local LLM)<br/>Think-Strip · Grounded Figures · HK 繁中 Guard · --eval"]
    ENRICH --> JSON
    JSON --> RANK["rank.py<br/>Event Clustering · Time Decay · Publisher Cap · Quotas"]
    RANK --> SERVE["serve.py (127.0.0.1:4173)<br/>Live Server + /api/refresh OR --export-static --archive"]
```

---

## Quick Start

### 1. Preview Instantly (No Network or API Key Required)

```bash
cd site
python3 serve.py --stories data/stories.example.json    # Windows: py -3 serve.py --stories data\stories.example.json
```

Open **`http://127.0.0.1:4173`** and try **`EN / 繁`**, **`▶ Listen`**, **`Saved`**, or keys **`J / K / S / L`**.

### 2. Fetch Live RSS Stories (Parallel)

```bash
cd site
python3 refresh.py                                      # Concurrent fetch + image cache + orphan pruning
```

Or click **`↻ Refresh`** right in the local masthead. `serve.py` reads `site/data/stories.json` on every request—no restart required.

### 3. Enrich & Grade Front Page With a Local Model (Optional)

With [Ollama](https://ollama.com/) running locally (e.g., `ollama pull qwen3.5:9b`):

```bash
cd site
python3 enrich.py --model qwen3.5:9b --workers 3 --limit 15   # Dry-run: add --dry-run
python3 enrich.py --eval                                      # Grade grounding, conciseness & HK 繁中 purity
```

Works with any OpenAI-compatible server via `--api-base` and `--api-key` (or `DESK_LLM_BASE_URL`, `DESK_LLM_MODEL`, `DESK_LLM_API_KEY`).

### 4. Export a Standalone Static Edition (+ Optional Dated Archive)

```bash
python3 site/serve.py --stories site/data/stories.example.json --export-static ./dist --archive
```

### 5. Optional Ticker Watchlist Tagging

Copy `site/data/watchlist.example.json` to `site/data/watchlist.json` to highlight watched equities on matching Tech & Business cards (with direct deep links on story pages). Leave absent to keep DESK purely editorial.

---

## Testing

All tests use Python's built-in `unittest` module (zero external test runners needed):

```bash
python3 -m unittest discover -s tests -v
python3 site/rank.py
```

---

## Project Layout

```text
site/
├── serve.py                 # Local HTTP server (127.0.0.1:4173), /api/refresh & --export-static --archive
├── refresh.py               # Parallel RSS fetcher, URL normalizer, binary image sniffer & pruner
├── enrich.py                # Parallel local LLM enricher (<think>-safe, grounded figures, HK 繁中 guard, --eval)
├── rank.py                  # Cross-publisher clusterer, time-decay ranker, publisher cap & inline self-checks
├── assets/site.css          # Print-inspired layout, masthead tools, comparative meters, <=800px stack & @media print
├── data/
│   ├── feeds.json           # Curated tech, business, science, sports & general feeds
│   ├── stories.example.json # Synthetic bilingual sample edition (all 5 sections)
│   └── watchlist.example.json # Optional ticker tagging config template
├── open-desk.cmd / serve.cmd / refresh.cmd
tests/
└── test_desk.py             # Stdlib unit tests covering rank, clustering, refresh, enrich, and serve
.github/workflows/
├── ci.yml                   # Python 3.11 & 3.12 unittest + static export checks
└── pages.yml                # Automated GitHub Pages deployment of the live bilingual demo
```

## License

MIT — see [LICENSE](LICENSE).
