# DESK

> A zero-dependency, local-first bilingual (`EN / 繁體中文`) magazine news front page with a built-in local LLM editorial enricher — written entirely in Python's standard library.

[![CI](https://github.com/charliewwww/desk-news/actions/workflows/ci.yml/badge.svg)](https://github.com/charliewwww/desk-news/actions/workflows/ci.yml)
![Python](https://img.shields.io/badge/Python-3.11%2B-3776AB?logo=python&logoColor=white)
![Dependencies](https://img.shields.io/badge/External_Dependencies-0-2EA043)
![Bilingual](https://img.shields.io/badge/UI-English_%2F_%E7%B9%81%E9%AB%94%E4%B8%AD%E6%96%87-E00000)
![License](https://img.shields.io/badge/License-MIT-blue)

**[Try the Live Bilingual Demo →](https://charliewwww.github.io/desk-news/)** *(click `EN / 繁` in the top-left masthead to toggle languages instantaneously)*

**DESK** turns curated RSS feeds into a calm, print-inspired local front page (`http://127.0.0.1:4173`) — crisp white canvas, black editorial typography, a single `#e00000` accent bar, deterministic regional ranking, parallel feed/image caching, and an optional zero-dependency local LLM enricher (`Ollama / vLLM / OpenAI-compatible`) with grounded-number verification.

---

## Highlights

- **Zero external dependencies:** 100% Python 3 standard library (`http.server`, `urllib.request`, `concurrent.futures`, `xml.etree`, `struct`, `json`, `re`, `hashlib`). No `pip install`, no frontend bundler, zero package rot.
- **Built-in Local LLM Editorial Enricher (`site/enrich.py`):**
  - Calls any local **Ollama**, **vLLM**, or **OpenAI-compatible** endpoint using pure `urllib.request`.
  - Produces structured bilingual (`EN + 繁體中文`) plain-language headlines (`plain` / `plain_zh`), one-sentence *"why it matters"* context (`why` / `why_zh`), grounded comparative meters (`compare`), and bullet facts (`facts` / `facts_zh`).
  - **Anti-hallucination figure check:** `validate_enrichment()` extracts every numeric token in `compare[].value` and drops any figure not present in the source headline/description.
- **Deterministic Regional & Topic Ranking (`site/rank.py`):**
  - Enforces editorial section quotas (`5` Technology & AI, `3` Business, `3` Science, `3` Sports, `1` Other) with automatic overflow borrowing.
  - Prioritizes Hong Kong, Singapore, US, and China relevance while reserving a global diversity slot — carefully stripping publisher names (so *"South China Morning Post"* never triggers a `"China"` match) and distinguishing `"US$"` or lowercase `"us"` from `"U.S."` / `"USA"`.
- **Fast, Safe Systems Engineering (`site/refresh.py`, `site/serve.py`):**
  - **Concurrent refresh:** Fetches all 19 RSS feeds and front-page images in parallel (`ThreadPoolExecutor`) while preserving deterministic merge order and automatically pruning orphan cached images.
  - **Pure-stdlib binary image sniffing:** Measures pixel width directly from `PNG`, `GIF`, `WebP (VP8/VP8L/VP8X)`, and `JPEG SOF` binary headers using `struct`, upgrades low-res BBC/CDN renditions, and swaps files atomically (`*.tmp` / `*.part` → `.replace()`).
  - **Newsroom-respecting & hardened:** Never scrapes full article bodies, enforces `http://`/`https://` URL scheme validation on story links, escapes all HTML, and blocks path traversal on `/images/`.
- **Static Site Export (`--export-static`):** Builds a self-contained HTML/CSS edition ready for offline reading or GitHub Pages.

---

## Architecture

```mermaid
flowchart LR
    FEEDS["site/data/feeds.json<br/>19 Curated RSS Sources"] --> REFRESH["refresh.py (Parallel)<br/>Normalize URLs · Dedup · Cache Images · Prune Stale"]
    REFRESH --> JSON["site/data/stories.json<br/>Atomic Writes · Preserves Enriched Fields"]
    JSON --> ENRICH["enrich.py (Zero-Dep Local LLM)<br/>Ollama / vLLM · Bilingual EN + 繁中 · Grounded Figures Check"]
    ENRICH --> JSON
    JSON --> RANK["rank.py<br/>Topic Quotas · Geo-Affinity · Diversity Slot"]
    RANK --> SERVE["serve.py (127.0.0.1:4173)<br/>Live Server OR --export-static (GitHub Pages)"]
```

---

## Quick Start

### 1. Preview Instantly (No Network or API Key Required)

```bash
cd site
python3 serve.py --stories data/stories.example.json    # Windows: py -3 serve.py --stories data\stories.example.json
```

Open **`http://127.0.0.1:4173`** and click **`EN / 繁`** in the masthead.

### 2. Fetch Live RSS Stories (Parallel)

```bash
cd site
python3 refresh.py                                      # Concurrent fetch + image cache + orphan pruning
```

`serve.py` reads `site/data/stories.json` on every request—refreshing never requires restarting the server.

### 3. Enrich Front Page With a Local Model (Optional)

With [Ollama](https://ollama.com/) running locally (e.g., `ollama pull qwen2.5:7b`):

```bash
cd site
python3 enrich.py --model qwen2.5:7b --limit 15         # Dry-run preview: add --dry-run
```

Works with any OpenAI-compatible server via `--api-base` and `--api-key` (or `DESK_LLM_BASE_URL`, `DESK_LLM_MODEL`, `DESK_LLM_API_KEY`).

### 4. Export a Standalone Static Edition

```bash
python3 site/serve.py --stories site/data/stories.example.json --export-static ./dist
```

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
├── serve.py                 # Local HTTP server (127.0.0.1:4173) & --export-static builder
├── refresh.py               # Parallel RSS fetcher, URL normalizer, binary image sniffer & pruner
├── enrich.py                # Zero-dependency local LLM bilingual enricher + grounded-figure check
├── rank.py                  # Topic quota & geo-affinity ranker + inline assertions
├── assets/site.css          # Print-inspired layout, masthead, comparative meters, <=800px stack
├── data/
│   ├── feeds.json           # Curated tech, business, science, sports & general feeds
│   └── stories.example.json # Synthetic bilingual sample edition (all 5 sections)
├── open-desk.cmd / serve.cmd / refresh.cmd
tests/
└── test_desk.py             # Stdlib unit tests covering rank, refresh, enrich, and serve
.github/workflows/
├── ci.yml                   # Python 3.11 & 3.12 unittest + static export checks
└── pages.yml                # Automated GitHub Pages deployment of the live bilingual demo
```

## License

MIT — see [LICENSE](LICENSE).
