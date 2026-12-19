"""Local DESK front page. Reads data/stories.json on every request."""

import json
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from rank import label_for, select_front_page

ROOT = Path(__file__).resolve().parent
DATA = ROOT / "data"
STORIES_PATH = DATA / "stories.json"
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


def load_stories():
    if not STORIES_PATH.exists():
        return {"updated": "", "stories": []}
    return json.loads(STORIES_PATH.read_text(encoding="utf-8"))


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


def page_shell(title, body):
    return f"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{escape(title)}</title>
<link rel="stylesheet" href="/assets/site.css">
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
  <a class="word" href="/">DESK</a>
  <p class="mast-side mast-date">{bi(format_today(), format_today_zh())}</p>
</header>
{body}
</div>
<script>
(function () {{
  var root = document.documentElement;
  var button = document.getElementById("lang-switch");
  if (!button) return;
  function mark() {{
    button.setAttribute("aria-pressed", root.getAttribute("data-lang") === "zh" ? "true" : "false");
  }}
  mark();
  button.addEventListener("click", function () {{
    var next = root.getAttribute("data-lang") === "zh" ? "en" : "zh";
    if (next === "zh") {{
      root.lang = "zh-Hant";
      root.setAttribute("data-lang", "zh");
    }} else {{
      root.lang = "en";
      root.removeAttribute("data-lang");
    }}
    try {{ localStorage.setItem("desk-lang", next); }} catch (e) {{}}
    mark();
  }});
}})();
</script>
</body>
</html>
"""


def picture(story):
    src = (story.get("image") or "").strip()
    if not src.startswith("/images/"):
        return ""
    return (
        f'<img class="photo" src="{escape(src)}" alt="{escape(story.get("title") or "")}">'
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


def card(story, heading):
    when = format_time(story.get("published"))
    meta = escape(story.get("publisher") or "")
    if when:
        meta = f"{meta} · {escape(when)}"
    topic = story.get("topic")
    return f"""<a class="card" href="/story/{escape(story.get("id"))}">
  {picture(story)}
  <p class="kicker">{bi(label_for(topic), LABELS_ZH.get(topic, ""))}</p>
  <{heading}>{bi(shown_title(story), shown_title_zh(story))}</{heading}>
  {why_block(story)}
  {source_block(story, 320)}
  {meters_block(story)}
  <p class="meta">{meta}</p>
</a>"""


def render_front(payload):
    stories = payload.get("stories") or []
    lead, _lead_topic, sections = select_front_page(stories)
    if lead is None:
        body = f"""<p class="empty">{bi("No stories yet. Run refresh.cmd, then reload this page.", "還沒有新聞。請先執行 refresh.cmd，然後重新載入。")}</p>"""
        return page_shell("DESK", body)

    parts = ['<main>', card(lead, "h1").replace('class="card"', 'class="card lead"', 1)]
    by_topic = {topic: (label, group) for topic, label, group in sections}

    def section_html(topic):
        label, group = by_topic[topic]
        cards = "\n".join(card(story, "h3") for story in group)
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
            note_en + "Pictures come from the source. The words on this page are written for this page.",
            note_zh + "圖片來自來源。本頁文字是為這一版寫的。",
        )
        + "</p></footer>"
    )
    parts.append("</main>")
    return page_shell("DESK", "\n".join(parts))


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


def render_story(story):
    when = format_time(story.get("published"))
    meta = escape(story.get("publisher") or "")
    if when:
        meta = f"{meta} · {escape(when)}"
    topic = story.get("topic")
    body = f"""<main class="story-page">
<p class="back"><a href="/">{bi("Front page", "頭版")}</a></p>
<p class="kicker">{bi(label_for(topic), LABELS_ZH.get(topic, ""))}</p>
<h1>{bi(shown_title(story), shown_title_zh(story))}</h1>
{why_block(story)}
{source_block(story, 900)}
{meters_block(story)}
{picture(story)}
{facts_block(story)}
<p class="meta">{meta}</p>
<p class="original-line"><a class="original" href="{escape(story.get("url"))}" target="_blank" rel="noreferrer noopener">{bi("Read the original story", "閱讀原文")}</a></p>
</main>"""
    return page_shell(f"{shown_title(story)} — DESK", body)


class Handler(BaseHTTPRequestHandler):
    server_version = "Desk/1.0"

    def log_message(self, fmt, *args):
        print("%s - %s" % (self.address_string(), fmt % args))

    def do_GET(self):
        path = self.path.split("?", 1)[0]
        if path == "/favicon.ico":
            self.send_response(204)
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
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
            body = page_shell("DESK", "<p class=\"empty\">The story file could not be read.</p>")
            self.send_bytes(500, body.encode("utf-8"), "text/html; charset=utf-8")
            return
        if path in {"/", "/index.html"}:
            body = render_front(payload)
            self.send_bytes(200, body.encode("utf-8"), "text/html; charset=utf-8")
            return
        if path.startswith("/story/"):
            story_id = path[len("/story/") :].strip("/")
            story = next(
                (item for item in payload.get("stories") or [] if item.get("id") == story_id),
                None,
            )
            if story is None:
                body = page_shell(
                    "DESK",
                    "<p class=\"empty\">This story is not on this computer.</p><p class=\"back\"><a href=\"/\">Front page</a></p>",
                )
                self.send_bytes(404, body.encode("utf-8"), "text/html; charset=utf-8")
                return
            body = render_story(story)
            self.send_bytes(200, body.encode("utf-8"), "text/html; charset=utf-8")
            return
        body = page_shell(
            "DESK",
            "<p class=\"empty\">This page is not on this computer.</p><p class=\"back\"><a href=\"/\">Front page</a></p>",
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


def main():
    server = Server((HOST, PORT), Handler)
    print(f"DESK at http://{HOST}:{PORT}", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("Stopped.", flush=True)
    finally:
        server.server_close()


if __name__ == "__main__":
    main()
