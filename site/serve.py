"""Local DESK front page. Reads data/stories.json on every request.

Pure Python standard library — zero external dependencies.
Supports:
- Live local server at http://127.0.0.1:4173 with on-demand `POST /api/refresh`
- Standalone static export (`--export-static`) + optional dated archive (`--archive`)
- Multi-source story clustering footnotes (`Also covered by: ...`)
- Optional ticker/watchlist tagging (`site/data/watchlist.json`, zero coupling)
- Minimalist client-side reading utilities (EN/繁 toggle, Listen audio brief,
  Saved bookmarks, Unread dimming, J/K/S/L keyboard navigation)
"""

from __future__ import annotations

import argparse
import json
import re
import shutil
import threading
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import quote, urlsplit

from rank import flat_front_page, label_for, select_front_page

ROOT = Path(__file__).resolve().parent
DATA = ROOT / "data"
STORIES_PATH = DATA / "stories.json"
WATCHLIST_PATH = DATA / "watchlist.json"
CSS_PATH = ROOT / "assets" / "site.css"
IMAGE_DIR = DATA / "images"
IMAGE_TYPES = {
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".png": "image/png",
    ".webp": "image/webp",
    ".gif": "image/gif",
    ".avif": "image/avif",
}
HOST = "127.0.0.1"
PORT = 4173
# Hong Kong has no daylight-saving time. Keep this in the standard library.
HKT = timezone(timedelta(hours=8))

_REFRESH_LOCK = threading.Lock()
_REFRESH_STATE: dict = {
    "running": False,
    "last_ok": None,
    "last_finished": "",
    "error": "",
}


def load_stories():
    if not STORIES_PATH.exists():
        return {"updated": "", "stories": []}
    return json.loads(STORIES_PATH.read_text(encoding="utf-8"))


def load_watchlist(path: Path | None = None) -> dict:
    """Load optional watchlist config (`site/data/watchlist.json`) if present."""
    target = path if path is not None else WATCHLIST_PATH
    if not target.exists():
        return {}
    try:
        data = json.loads(target.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, json.JSONDecodeError):
        return {}


def match_watchlist_tickers(story: dict, watchlist: dict) -> list[str]:
    """Return up to 3 watchlist tickers mentioned in a Tech/Business story."""
    if not watchlist:
        return []
    if story.get("topic") not in {"technology", "business"}:
        return []
    tickers_map = watchlist.get("tickers")
    if not isinstance(tickers_map, dict) or not tickers_map:
        return []

    haystack = " ".join(
        str(story.get(k) or "")
        for k in ("plain", "plain_zh", "title", "description", "why", "why_zh")
    )
    if not haystack.strip():
        return []

    matched: list[str] = []
    for symbol, aliases in tickers_map.items():
        if not isinstance(symbol, str) or not symbol.strip():
            continue
        alias_list = aliases if isinstance(aliases, list) else [aliases]
        hit = False
        for alias in alias_list:
            term = str(alias or "").strip()
            if not term:
                continue
            if any("\u4e00" <= ch <= "\u9fff" for ch in term):
                if term in haystack:
                    hit = True
                    break
            else:
                if re.search(rf"(?<![A-Za-z0-9]){re.escape(term)}(?![A-Za-z0-9])", haystack, flags=re.I):
                    hit = True
                    break
        if hit:
            matched.append(symbol.strip().upper())
            if len(matched) >= 3:
                break
    return matched


def escape(value):
    text = "" if value is None else str(value)
    return (
        text.replace("&", "&amp;")
        .replace("<", "&lt;")
        .replace(">", "&gt;")
        .replace('"', "&quot;")
    )


def format_time(value):
    if not value:
        return ""
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return ""
    local = parsed.astimezone(HKT)
    return f"{local.day} {local.strftime('%b %Y, %H:%M')} HKT"


def format_today():
    now = datetime.now(HKT)
    return f"{now.strftime('%A')}, {now.day} {now.strftime('%B %Y')}"


def format_today_zh():
    now = datetime.now(HKT)
    days = "一二三四五六日"
    return f"{now.year}年{now.month}月{now.day}日 星期{days[now.weekday()]}"


LABELS_ZH = {
    "technology": "科技與人工智能",
    "business": "商業",
    "science": "科學",
    "sports": "體育",
    "other": "其他新聞",
}


def bi(en, zh):
    """Show English and Traditional Chinese. The button picks one."""
    en = (en or "").strip()
    zh = (zh or "").strip() or en
    if not en:
        return ""
    return (
        f'<span class="t-en">{escape(en)}</span>'
        f'<span class="t-zh" lang="zh-Hant">{escape(zh)}</span>'
    )


def safe_http_url(url):
    """Allow only http:// or https:// links on outbound story anchors."""
    raw = (url or "").strip()
    if not raw:
        return ""
    scheme = urlsplit(raw).scheme.lower()
    if scheme not in {"http", "https"}:
        return ""
    return raw


def page_shell(
    title,
    body,
    *,
    asset_prefix="/",
    home_href="/",
    enable_live_refresh=False,
    is_front=False,
):
    css_href = f"{asset_prefix}assets/site.css"
    front_tools = ""
    if is_front:
        refresh_btn = (
            '<button type="button" class="tool-btn" id="refresh-btn" '
            'title="Refresh RSS feeds" aria-label="Refresh feeds">'
            f'{bi("↻ Refresh", "↻ 更新")}</button>'
            if enable_live_refresh
            else ""
        )
        front_tools = (
            '<button type="button" class="tool-btn" id="listen-btn" '
            'title="Listen to front-page summary" aria-label="Listen to front page">'
            f'{bi("▶ Listen", "▶ 朗讀")}</button>'
            '<button type="button" class="tool-btn" id="saved-filter-btn" '
            'aria-pressed="false" title="Show saved stories (S to save)">'
            f'{bi("Saved", "收藏")}<span class="tool-count" id="saved-count"></span></button>'
            f"{refresh_btn}"
        )

    return f"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{escape(title)}</title>
<link rel="stylesheet" href="{escape(css_href)}">
<script>
try {{
  if (localStorage.getItem("desk-lang") === "zh") {{
    document.documentElement.lang = "zh-Hant";
    document.documentElement.setAttribute("data-lang", "zh");
  }}
}} catch (e) {{}}
</script>
</head>
<body>
<div class="wrap">
<header class="mast">
  <div class="mast-tools">
    <p class="mast-side">{bi("Local edition", "本地版")}</p>
    <button type="button" class="lang-switch" id="lang-switch" aria-label="Switch language">
      <span class="opt">EN</span>
      <span class="opt">繁</span>
    </button>
  </div>
  <a class="word" href="{escape(home_href)}">DESK</a>
  <div class="mast-right">
    <p class="mast-side mast-date">{bi(format_today(), format_today_zh())}</p>
    {f'<div class="mast-actions">{front_tools}</div>' if front_tools else ''}
  </div>
</header>
{body}
</div>
<script>
(function () {{
  var root = document.documentElement;
  var langBtn = document.getElementById("lang-switch");
  var SAVED_KEY = "desk-saved";
  var READ_KEY = "desk-read";

  function readList(key) {{
    try {{
      var raw = localStorage.getItem(key);
      var arr = raw ? JSON.parse(raw) : [];
      return Array.isArray(arr) ? arr : [];
    }} catch (e) {{ return []; }}
  }}

  function writeList(key, items) {{
    try {{ localStorage.setItem(key, JSON.stringify(items.slice(-200))); }} catch (e) {{}}
  }}

  function isZh() {{ return root.getAttribute("data-lang") === "zh"; }}

  function markLang() {{
    if (langBtn) langBtn.setAttribute("aria-pressed", isZh() ? "true" : "false");
  }}

  function toggleLang() {{
    var next = isZh() ? "en" : "zh";
    if (next === "zh") {{
      root.lang = "zh-Hant";
      root.setAttribute("data-lang", "zh");
    }} else {{
      root.lang = "en";
      root.removeAttribute("data-lang");
    }}
    try {{ localStorage.setItem("desk-lang", next); }} catch (e) {{}}
    markLang();
  }}

  markLang();
  if (langBtn) langBtn.addEventListener("click", toggleLang);

  // Saved bookmarks + Seen/Read tracking
  var savedSet = new Set(readList(SAVED_KEY));
  var readSet = new Set(readList(READ_KEY));
  var savedOnly = false;
  var savedFilterBtn = document.getElementById("saved-filter-btn");
  var savedCountEl = document.getElementById("saved-count");
  var emptySavedEl = document.getElementById("saved-empty");

  function syncCardStates() {{
    var items = document.querySelectorAll(".story-item[data-story-id]");
    var visibleCount = 0;
    items.forEach(function (el) {{
      var sid = el.getAttribute("data-story-id");
      var isSaved = savedSet.has(sid);
      var isRead = readSet.has(sid);
      el.classList.toggle("is-saved", isSaved);
      el.classList.toggle("is-read", isRead);
      var btn = el.querySelector(".save-btn");
      if (btn) {{
        btn.setAttribute("aria-pressed", isSaved ? "true" : "false");
        btn.textContent = isSaved ? "★" : "☆";
      }}
      var hidden = savedOnly && !isSaved;
      el.hidden = hidden;
      if (!hidden) visibleCount += 1;
    }});
    document.querySelectorAll("main > section, .pair > section").forEach(function (sec) {{
      var anyVis = Array.prototype.some.call(
        sec.querySelectorAll(".story-item"),
        function (item) {{ return !item.hidden; }}
      );
      sec.hidden = savedOnly && !anyVis;
    }});
    document.querySelectorAll(".pair").forEach(function (pair) {{
      var anySec = Array.prototype.some.call(
        pair.querySelectorAll("section"),
        function (s) {{ return !s.hidden; }}
      );
      pair.hidden = savedOnly && !anySec;
    }});
    if (emptySavedEl) emptySavedEl.hidden = !(savedOnly && visibleCount === 0);
    if (savedCountEl) savedCountEl.textContent = savedSet.size ? " (" + savedSet.size + ")" : "";
    if (savedFilterBtn) savedFilterBtn.setAttribute("aria-pressed", savedOnly ? "true" : "false");

    var storySaveBtn = document.getElementById("story-save-btn");
    if (storySaveBtn) {{
      var pageId = storySaveBtn.getAttribute("data-story-id");
      var on = savedSet.has(pageId);
      storySaveBtn.setAttribute("aria-pressed", on ? "true" : "false");
      storySaveBtn.classList.toggle("is-active", on);
    }}
  }}

  function toggleSaved(sid) {{
    if (!sid) return;
    if (savedSet.has(sid)) savedSet.delete(sid);
    else savedSet.add(sid);
    writeList(SAVED_KEY, Array.from(savedSet));
    syncCardStates();
  }}

  document.addEventListener("click", function (ev) {{
    var saveBtn = ev.target.closest(".save-btn, #story-save-btn");
    if (saveBtn) {{
      ev.preventDefault();
      ev.stopPropagation();
      toggleSaved(saveBtn.getAttribute("data-story-id"));
      return;
    }}
    var cardLink = ev.target.closest("a.card[data-story-id]");
    if (cardLink) {{
      var sid = cardLink.getAttribute("data-story-id");
      if (sid && !readSet.has(sid)) {{
        readSet.add(sid);
        writeList(READ_KEY, Array.from(readSet));
      }}
    }}
  }});

  // Mark story page as read upon visit
  var storyMain = document.querySelector("main.story-page[data-story-id]");
  if (storyMain) {{
    var currentId = storyMain.getAttribute("data-story-id");
    if (currentId && !readSet.has(currentId)) {{
      readSet.add(currentId);
      writeList(READ_KEY, Array.from(readSet));
    }}
  }}

  if (savedFilterBtn) {{
    savedFilterBtn.addEventListener("click", function () {{
      savedOnly = !savedOnly;
      syncCardStates();
    }});
  }}
  syncCardStates();

  // Keyboard navigation (J / K / Enter / S / L / Esc)
  var focusIdx = -1;
  function visibleItems() {{
    return Array.prototype.filter.call(
      document.querySelectorAll(".story-item[data-story-id]"),
      function (el) {{ return !el.hidden; }}
    );
  }}
  function setFocus(idx) {{
    var items = visibleItems();
    items.forEach(function (el) {{ el.classList.remove("is-kbd-focus"); }});
    if (idx < 0 || idx >= items.length) {{ focusIdx = -1; return; }}
    focusIdx = idx;
    var target = items[focusIdx];
    target.classList.add("is-kbd-focus");
    target.scrollIntoView({{ block: "nearest", behavior: "smooth" }});
  }}
  document.addEventListener("keydown", function (ev) {{
    if (ev.metaKey || ev.ctrlKey || ev.altKey) return;
    var tag = (ev.target && ev.target.tagName || "").toLowerCase();
    if (tag === "input" || tag === "textarea" || tag === "select") return;
    var key = ev.key.toLowerCase();
    var items = visibleItems();
    if (key === "j" && items.length) {{
      ev.preventDefault();
      setFocus(Math.min(items.length - 1, focusIdx + 1));
    }} else if (key === "k" && items.length) {{
      ev.preventDefault();
      setFocus(Math.max(0, focusIdx <= 0 ? 0 : focusIdx - 1));
    }} else if (key === "enter" && focusIdx >= 0 && items[focusIdx]) {{
      var link = items[focusIdx].querySelector("a.card");
      if (link) link.click();
    }} else if (key === "s" && focusIdx >= 0 && items[focusIdx]) {{
      ev.preventDefault();
      toggleSaved(items[focusIdx].getAttribute("data-story-id"));
    }} else if (key === "l") {{
      toggleLang();
    }} else if (key === "escape") {{
      setFocus(-1);
      if (savedOnly) {{ savedOnly = false; syncCardStates(); }}
    }}
  }});

  // Hands-free Commute Audio Brief via browser Web Speech API
  var listenBtn = document.getElementById("listen-btn");
  if (listenBtn) {{
    if (typeof window.speechSynthesis === "undefined") {{
      listenBtn.hidden = true;
    }} else {{
      var speaking = false;
      function stopSpeech() {{
        try {{ window.speechSynthesis.cancel(); }} catch (e) {{}}
        speaking = false;
        listenBtn.setAttribute("aria-pressed", "false");
        listenBtn.classList.remove("is-active");
        document.querySelectorAll(".story-item.is-speaking").forEach(function (el) {{
          el.classList.remove("is-speaking");
        }});
      }}
      window.addEventListener("beforeunload", stopSpeech);
      listenBtn.addEventListener("click", function () {{
        if (speaking) {{ stopSpeech(); return; }}
        var items = visibleItems();
        if (!items.length) return;
        speaking = true;
        listenBtn.setAttribute("aria-pressed", "true");
        listenBtn.classList.add("is-active");
        var langCode = isZh() ? "zh-HK" : "en-US";
        var cls = isZh() ? ".t-zh" : ".t-en";
        var queue = items.map(function (el) {{
          var h = el.querySelector("h1 " + cls + ", h3 " + cls) || el.querySelector("h1, h3");
          var w = el.querySelector(".why " + cls) || el.querySelector(".why");
          var text = ((h && h.textContent) || "").trim();
          var why = ((w && w.textContent) || "").trim();
          return {{ el: el, text: why ? text + ". " + why : text }};
        }}).filter(function (row) {{ return row.text; }});
        var pos = 0;
        function nextUtterance() {{
          if (!speaking || pos >= queue.length) {{ stopSpeech(); return; }}
          document.querySelectorAll(".story-item.is-speaking").forEach(function (e) {{
            e.classList.remove("is-speaking");
          }});
          var current = queue[pos++];
          current.el.classList.add("is-speaking");
          var u = new SpeechSynthesisUtterance(current.text);
          u.lang = langCode;
          u.rate = 1.02;
          u.onend = nextUtterance;
          u.onerror = stopSpeech;
          window.speechSynthesis.speak(u);
        }}
        nextUtterance();
      }});
    }}
  }}

  // Local-only 1-click RSS refresh
  var refreshBtn = document.getElementById("refresh-btn");
  if (refreshBtn) {{
    refreshBtn.addEventListener("click", function () {{
      if (refreshBtn.disabled) return;
      refreshBtn.disabled = true;
      refreshBtn.classList.add("is-active");
      fetch("/api/refresh", {{ method: "POST" }})
        .then(function () {{
          var timer = setInterval(function () {{
            fetch("/api/refresh/status")
              .then(function (r) {{ return r.json(); }})
              .then(function (st) {{
                if (!st.running) {{
                  clearInterval(timer);
                  if (st.last_ok) {{ window.location.reload(); }}
                  else {{
                    refreshBtn.disabled = false;
                    refreshBtn.classList.remove("is-active");
                  }}
                }}
              }})
              .catch(function () {{
                clearInterval(timer);
                refreshBtn.disabled = false;
                refreshBtn.classList.remove("is-active");
              }});
          }}, 1200);
        }})
        .catch(function () {{
          refreshBtn.disabled = false;
          refreshBtn.classList.remove("is-active");
        }});
    }});
  }}
}})();
</script>
</body>
</html>
"""


def picture(story, *, asset_prefix="/"):
    src = (story.get("image") or "").strip()
    if not src.startswith("/images/"):
        return ""
    resolved = asset_prefix + src.lstrip("/")
    return (
        f'<img class="photo" src="{escape(resolved)}" alt="{escape(story.get("title") or "")}">'
    )


def shown_title(story):
    return (story.get("plain") or story.get("title") or "").strip()


def shown_title_zh(story):
    return (story.get("plain_zh") or "").strip()


def meters_block(story):
    cells = []
    for row in story.get("compare") or []:
        if not isinstance(row, dict):
            continue
        value = str(row.get("value") or "").strip()
        label = str(row.get("label") or "").strip()
        if not value or not label or value.casefold() == "no figure":
            continue
        value_zh = str(row.get("value_zh") or "").strip()
        label_zh = str(row.get("label_zh") or "").strip()
        cells.append(
            f'<div class="meter"><p class="num">{bi(value, value_zh)}</p>'
            f'<p class="num-label">{bi(label, label_zh)}</p></div>'
        )
    if not cells:
        return ""
    return f'<div class="meters">{"".join(cells)}</div>'


def why_block(story):
    why = (story.get("why") or story.get("insight") or "").strip()
    if not why:
        return ""
    return f'<p class="why">{bi(why, story.get("why_zh") or "")}</p>'


def clip_text(text, limit):
    text = " ".join((text or "").split())
    if len(text) <= limit:
        return text
    cut = text[:limit].rsplit(" ", 1)[0].strip(" .,;:")
    return (cut or text[:limit].strip()) + "…"


def source_block(story, limit):
    """Show the source opening when this story has no comparison yet."""
    if (story.get("why") or story.get("insight") or "").strip():
        return ""
    if story.get("compare") or story.get("facts"):
        return ""
    text = clip_text(story.get("summary") or story.get("description") or "", limit)
    if not text:
        return ""
    return f'<p class="why">{escape(text)}</p>'


def also_covered_line(story) -> str:
    """Compact multi-publisher cluster credit on front-page cards."""
    alts = [
        str(item.get("publisher") or "").strip()
        for item in (story.get("also_covered") or [])
        if isinstance(item, dict) and str(item.get("publisher") or "").strip()
    ]
    if not alts:
        return ""
    joined = " · ".join(alts[:3])
    return f'<p class="also-covered">{bi(f"Also covered by: {joined}", f"同時報道：{joined}")}</p>'


def ticker_badges_html(story, watchlist: dict, *, linkable: bool = False) -> str:
    """Render optional watchlist ticker tags (links to local MarketPulse on story pages)."""
    tickers = match_watchlist_tickers(story, watchlist)
    if not tickers:
        return ""
    mp_base = safe_http_url(watchlist.get("marketpulse_url") or "")
    pills = []
    for sym in tickers:
        if linkable and mp_base:
            href = f"{mp_base.rstrip('/')}/tickers?ticker={quote(sym)}"
            pills.append(
                f'<a class="ticker-tag ticker-link" href="{escape(href)}" '
                f'target="_blank" rel="noreferrer noopener">{escape(sym)} ↗</a>'
            )
        else:
            pills.append(f'<span class="ticker-tag">{escape(sym)}</span>')
    return f'<span class="ticker-tags">{"".join(pills)}</span>'


def card(story, heading, *, asset_prefix="/", static_links=False, is_lead=False, watchlist=None):
    when = format_time(story.get("published"))
    meta = escape(story.get("publisher") or "")
    if when:
        meta = f"{meta} · {escape(when)}"
    topic = story.get("topic")
    sid = escape(story.get("id"))
    href = f"story/{sid}/index.html" if static_links else f"/story/{sid}"
    card_cls = "card lead" if is_lead else "card"
    item_cls = "story-item lead-item" if is_lead else "story-item"
    badges = ticker_badges_html(story, watchlist or {}, linkable=False)
    kicker_inner = bi(label_for(topic), LABELS_ZH.get(topic, ""))
    return f"""<div class="{item_cls}" data-story-id="{sid}">
<a class="{card_cls}" href="{href}" data-story-id="{sid}">
  {picture(story, asset_prefix=asset_prefix)}
  <p class="kicker">{kicker_inner}{badges}</p>
  <{heading}>{bi(shown_title(story), shown_title_zh(story))}</{heading}>
  {why_block(story)}
  {source_block(story, 320)}
  {meters_block(story)}
  <p class="meta">{meta}</p>
  {also_covered_line(story)}
</a>
<button type="button" class="save-btn" data-story-id="{sid}" aria-pressed="false" aria-label="Save story" title="Save for later (S)">☆</button>
</div>"""


def render_front(
    payload,
    *,
    asset_prefix="/",
    home_href="/",
    static_links=False,
    enable_live_refresh=False,
    watchlist=None,
):
    stories = payload.get("stories") or []
    lead, _lead_topic, sections = select_front_page(stories)
    if lead is None:
        body = f"""<p class="empty">{bi("No stories yet. Run refresh.cmd, then reload this page.", "還沒有新聞。請先執行 refresh.cmd，然後重新載入。")}</p>"""
        return page_shell(
            "DESK",
            body,
            asset_prefix=asset_prefix,
            home_href=home_href,
            enable_live_refresh=enable_live_refresh,
            is_front=True,
        )

    wl = watchlist if watchlist is not None else load_watchlist()
    parts = [
        "<main>",
        f'<p class="empty" id="saved-empty" hidden>{bi("No saved stories yet. Click ☆ on any card or press S to bookmark.", "暫無收藏新聞。點擊卡片上的 ☆ 或按 S 鍵即可收藏。")}</p>',
        card(
            lead,
            "h1",
            asset_prefix=asset_prefix,
            static_links=static_links,
            is_lead=True,
            watchlist=wl,
        ),
    ]
    by_topic = {topic: (label, group) for topic, label, group in sections}

    def section_html(topic):
        label, group = by_topic[topic]
        cards = "\n".join(
            card(
                story,
                "h3",
                asset_prefix=asset_prefix,
                static_links=static_links,
                watchlist=wl,
            )
            for story in group
        )
        layout = "list" if topic in {"science", "sports", "other"} else "stack"
        return f"""<section id="{escape(topic)}">
  <h2 class="section-name">{bi(label, LABELS_ZH.get(topic, ""))}</h2>
  <div class="{layout}">
    {cards}
  </div>
</section>"""

    for topic in ("technology", "business"):
        if topic in by_topic:
            parts.append(section_html(topic))

    science = "science" in by_topic
    sports = "sports" in by_topic
    if science and sports:
        parts.append('<div class="pair">')
        parts.append(section_html("science"))
        parts.append(section_html("sports"))
        parts.append("</div>")
    elif science:
        parts.append(section_html("science"))
    elif sports:
        parts.append(section_html("sports"))

    if "other" in by_topic:
        parts.append(section_html("other"))

    updated = format_time(payload.get("updated"))
    note_en = f"Updated {updated}. " if updated else ""
    note_zh = f"更新時間 {updated}。" if updated else ""
    parts.append(
        "<footer class=\"colophon\"><p>"
        + bi(
            note_en + "Pictures come from the source. The words on this page are written for this page. Keys: J/K move · S save · L language.",
            note_zh + "圖片來自來源。本頁文字是為這一版寫的。快捷鍵：J/K 切換 · S 收藏 · L 語言。",
        )
        + "</p></footer>"
    )
    parts.append("</main>")
    return page_shell(
        "DESK",
        "\n".join(parts),
        asset_prefix=asset_prefix,
        home_href=home_href,
        enable_live_refresh=enable_live_refresh,
        is_front=True,
    )


def facts_block(story):
    facts = [str(item).strip() for item in (story.get("facts") or []) if str(item).strip()]
    facts_zh = [str(item).strip() for item in (story.get("facts_zh") or [])]
    if not facts:
        return ""
    items = []
    for index, fact in enumerate(facts):
        zh = facts_zh[index] if index < len(facts_zh) else ""
        items.append(f"<li>{bi(fact, zh)}</li>")
    return (
        f'<section class="facts"><h2>{bi("Facts", "事實")}</h2>'
        f'<ul>{"".join(items)}</ul></section>'
    )


def also_covered_section(story) -> str:
    """Clickable multi-publisher coverage list on the story detail page."""
    rows = []
    for item in story.get("also_covered") or []:
        if not isinstance(item, dict):
            continue
        pub = str(item.get("publisher") or "").strip()
        href = safe_http_url(item.get("url") or "")
        title = str(item.get("title") or "").strip()
        if not pub:
            continue
        if href:
            rows.append(
                f'<li><a href="{escape(href)}" target="_blank" rel="noreferrer noopener">'
                f'{escape(pub)}{f" — {escape(title)}" if title else ""} ↗</a></li>'
            )
        else:
            rows.append(f"<li>{escape(pub)}</li>")
    if not rows:
        return ""
    return (
        f'<section class="facts also-section"><h2>{bi("Also covered by", "同時報道")}</h2>'
        f'<ul>{"".join(rows)}</ul></section>'
    )


def render_story(story, *, asset_prefix="/", home_href="/", watchlist=None):
    when = format_time(story.get("published"))
    meta = escape(story.get("publisher") or "")
    if when:
        meta = f"{meta} · {escape(when)}"
    topic = story.get("topic")
    sid = escape(story.get("id"))
    safe_url = safe_http_url(story.get("url"))
    original_link = (
        f'<p class="original-line"><a class="original" href="{escape(safe_url)}" target="_blank" rel="noreferrer noopener">{bi("Read the original story", "閱讀原文")}</a></p>'
        if safe_url
        else ""
    )
    wl = watchlist if watchlist is not None else load_watchlist()
    badges = ticker_badges_html(story, wl, linkable=True)
    body = f"""<main class="story-page" data-story-id="{sid}">
<div class="story-bar">
  <p class="back"><a href="{escape(home_href)}">{bi("Front page", "頭版")}</a></p>
  <button type="button" class="tool-btn" id="story-save-btn" data-story-id="{sid}" aria-pressed="false">{bi("☆ Save", "☆ 收藏")}</button>
</div>
<p class="kicker">{bi(label_for(topic), LABELS_ZH.get(topic, ""))}{badges}</p>
<h1>{bi(shown_title(story), shown_title_zh(story))}</h1>
{why_block(story)}
{source_block(story, 900)}
{meters_block(story)}
{picture(story, asset_prefix=asset_prefix)}
{facts_block(story)}
{also_covered_section(story)}
<p class="meta">{meta}</p>
{original_link}
</main>"""
    return page_shell(
        f"{shown_title(story)} — DESK",
        body,
        asset_prefix=asset_prefix,
        home_href=home_href,
        is_front=False,
    )


def export_static(out_dir, *, stories_path=None, archive=False, watchlist=None):
    """Build a standalone static HTML/CSS edition (e.g. for GitHub Pages)."""
    out = Path(out_dir)
    source = Path(stories_path) if stories_path else STORIES_PATH
    payload = json.loads(source.read_text(encoding="utf-8")) if source.exists() else {"updated": "", "stories": []}
    wl = watchlist if watchlist is not None else {}

    (out / "assets").mkdir(parents=True, exist_ok=True)
    shutil.copy2(CSS_PATH, out / "assets" / "site.css")

    front_html = render_front(
        payload,
        asset_prefix="./",
        home_href="./index.html",
        static_links=True,
        enable_live_refresh=False,
        watchlist=wl,
    )
    (out / "index.html").write_text(front_html, encoding="utf-8")

    front_stories = flat_front_page(payload.get("stories") or [])
    for story in front_stories:
        sid = (story.get("id") or "").strip()
        if not sid:
            continue
        story_dir = out / "story" / sid
        story_dir.mkdir(parents=True, exist_ok=True)
        story_html = render_story(
            story,
            asset_prefix="../../",
            home_href="../../index.html",
            watchlist=wl,
        )
        (story_dir / "index.html").write_text(story_html, encoding="utf-8")

        img = (story.get("image") or "").strip()
        if img.startswith("/images/"):
            img_name = Path(img).name
            src_img = IMAGE_DIR / img_name
            if src_img.is_file():
                (out / "images").mkdir(parents=True, exist_ok=True)
                shutil.copy2(src_img, out / "images" / img_name)

    if archive:
        date_str = datetime.now(HKT).strftime("%Y-%m-%d")
        if payload.get("updated"):
            try:
                parsed = datetime.fromisoformat(str(payload["updated"]).replace("Z", "+00:00"))
                date_str = parsed.astimezone(HKT).strftime("%Y-%m-%d")
            except ValueError:
                pass
        arch_dir = out / "archive" / date_str
        arch_dir.mkdir(parents=True, exist_ok=True)
        arch_html = render_front(
            payload,
            asset_prefix="../../",
            home_href="../../index.html",
            static_links=True,
            enable_live_refresh=False,
            watchlist=wl,
        )
        # Rewrite relative story links inside archive/YYYY-MM-DD/index.html to point to ../../story/...
        arch_html = arch_html.replace('href="story/', 'href="../../story/')
        (arch_dir / "index.html").write_text(arch_html, encoding="utf-8")

    return out


def trigger_background_refresh() -> bool:
    """Start `refresh.main()` once in a background daemon thread; coalesce duplicate triggers."""
    with _REFRESH_LOCK:
        if _REFRESH_STATE["running"]:
            return False
        _REFRESH_STATE["running"] = True
        _REFRESH_STATE["error"] = ""

    def _worker():
        ok = False
        err = ""
        try:
            import refresh as _refresh_mod

            rc = _refresh_mod.main()
            ok = rc == 0
            if not ok:
                err = f"refresh exited with code {rc}"
        except Exception as exc:
            err = str(exc)
        finally:
            with _REFRESH_LOCK:
                _REFRESH_STATE["running"] = False
                _REFRESH_STATE["last_ok"] = ok
                _REFRESH_STATE["last_finished"] = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
                _REFRESH_STATE["error"] = err

    threading.Thread(target=_worker, daemon=True, name="desk-refresh").start()
    return True


def get_refresh_status() -> dict:
    with _REFRESH_LOCK:
        return dict(_REFRESH_STATE)


class Handler(BaseHTTPRequestHandler):
    server_version = "Desk/1.1"

    def log_message(self, fmt, *args):
        print("%s - %s" % (self.address_string(), fmt % args))

    def do_POST(self):
        path = self.path.split("?", 1)[0]
        if path == "/api/refresh":
            started = trigger_background_refresh()
            body = json.dumps({"started": started, **get_refresh_status()}).encode("utf-8")
            self.send_bytes(202, body, "application/json; charset=utf-8")
            return
        self.send_response(404)
        self.end_headers()

    def do_GET(self):
        path = self.path.split("?", 1)[0]
        if path == "/favicon.ico":
            self.send_response(204)
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            return
        if path == "/api/refresh/status":
            body = json.dumps(get_refresh_status()).encode("utf-8")
            self.send_bytes(200, body, "application/json; charset=utf-8")
            return
        if path == "/assets/site.css":
            self.send_bytes(200, CSS_PATH.read_bytes(), "text/css; charset=utf-8")
            return
        if path.startswith("/images/"):
            name = path[len("/images/") :]
            suffix = Path(name).suffix.lower()
            if (
                not name
                or name != Path(name).name
                or suffix not in IMAGE_TYPES
            ):
                self.send_response(404)
                self.end_headers()
                return
            file_path = IMAGE_DIR / name
            if not file_path.is_file():
                self.send_response(404)
                self.end_headers()
                return
            self.send_bytes(200, file_path.read_bytes(), IMAGE_TYPES[suffix])
            return
        try:
            payload = load_stories()
        except (OSError, json.JSONDecodeError):
            body = page_shell("DESK", '<p class="empty">The story file could not be read.</p>')
            self.send_bytes(500, body.encode("utf-8"), "text/html; charset=utf-8")
            return
        if path in {"/", "/index.html"}:
            body = render_front(payload, enable_live_refresh=True)
            self.send_bytes(200, body.encode("utf-8"), "text/html; charset=utf-8")
            return
        if path.startswith("/story/"):
            story_id = path[len("/story/") :].strip("/")
            # Use clustered front-page view first so `also_covered` links appear on story pages.
            front_map = {item.get("id"): item for item in flat_front_page(payload.get("stories") or [])}
            story = front_map.get(story_id) or next(
                (item for item in payload.get("stories") or [] if item.get("id") == story_id),
                None,
            )
            if story is None:
                body = page_shell(
                    "DESK",
                    '<p class="empty">This story is not on this computer.</p><p class="back"><a href="/">Front page</a></p>',
                )
                self.send_bytes(404, body.encode("utf-8"), "text/html; charset=utf-8")
                return
            body = render_story(story)
            self.send_bytes(200, body.encode("utf-8"), "text/html; charset=utf-8")
            return
        body = page_shell(
            "DESK",
            '<p class="empty">This page is not on this computer.</p><p class="back"><a href="/">Front page</a></p>',
        )
        self.send_bytes(404, body.encode("utf-8"), "text/html; charset=utf-8")

    def send_bytes(self, status, data, content_type):
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(data)


class Server(ThreadingHTTPServer):
    allow_reuse_address = True


def main(argv=None):
    global STORIES_PATH
    parser = argparse.ArgumentParser(description="Serve or export DESK bilingual news front page.")
    parser.add_argument("--host", default=HOST, help=f"Bind host (default: {HOST})")
    parser.add_argument("--port", type=int, default=PORT, help=f"Bind port (default: {PORT})")
    parser.add_argument("--stories", type=Path, default=None, help="Override path to stories.json")
    parser.add_argument(
        "--export-static",
        type=Path,
        default=None,
        help="Export a standalone static HTML/CSS site to this folder instead of starting HTTP server",
    )
    parser.add_argument(
        "--archive",
        action="store_true",
        help="When exporting static HTML, also write a dated edition under archive/YYYY-MM-DD/",
    )
    args = parser.parse_args(argv)
    if args.stories is not None:
        STORIES_PATH = args.stories
    if args.export_static is not None:
        out = export_static(args.export_static, stories_path=STORIES_PATH, archive=args.archive)
        print(f"Exported static DESK edition to {out}", flush=True)
        return
    server = Server((args.host, args.port), Handler)
    print(f"DESK at http://{args.host}:{args.port}", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("Stopped.", flush=True)
    finally:
        server.server_close()


if __name__ == "__main__":
    main()
