"""Fetch official feeds and merge them into data/stories.json.

Existing summaries stay with their story URL. A feed that fails is skipped.
The process exits 0 when stories.json contains at least one story.
"""

import argparse
import hashlib
import html
import json
import re
import struct
import sys
import urllib.error
import urllib.request
import xml.etree.ElementTree as ET
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from pathlib import Path
from urllib.parse import parse_qsl, urlencode, urljoin, urlsplit, urlunsplit

ROOT = Path(__file__).resolve().parent
DATA = ROOT / "data"
FEEDS_PATH = DATA / "feeds.json"
STORIES_PATH = DATA / "stories.json"
MAX_BYTES = 2_000_000
PER_FEED = 40
UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/122.0.0.0 Safari/537.36"
)
TOPIC_RANK = {
    "technology": 0,
    "business": 1,
    "science": 2,
    "sports": 2,
    "other": 3,
}


def local_name(tag):
    return tag.rsplit("}", 1)[-1]


def strip_html(value):
    text = html.unescape(value or "")
    text = re.sub(r"(?is)<script\b.*?>.*?</script>", " ", text)
    text = re.sub(r"(?is)<style\b.*?>.*?</style>", " ", text)
    text = re.sub(r"(?s)<[^>]+>", " ", text)
    text = text.replace("\xa0", " ")
    return re.sub(r"\s+", " ", text).strip()


def clip(text, limit):
    text = (text or "").strip()
    if len(text) <= limit:
        return text
    cut = text[:limit].rsplit(" ", 1)[0].strip()
    return cut or text[:limit].strip()


def normalize_url(url):
    parts = urlsplit(url.strip())
    query = [
        (key, value)
        for key, value in parse_qsl(parts.query, keep_blank_values=True)
        if not key.lower().startswith(("utm_", "at_"))
        and key.lower() not in {"fbclid", "mc_cid", "mc_eid", "cmpid"}
    ]
    query.sort()
    path = parts.path.rstrip("/") or "/"
    return urlunsplit(
        (parts.scheme.lower(), parts.netloc.lower(), path, urlencode(query), "")
    )


def story_id(url):
    return hashlib.sha256(url.encode("utf-8")).hexdigest()[:16]


def parse_date(value):
    value = (value or "").strip()
    if not value:
        return ""
    parsed = None
    try:
        parsed = parsedate_to_datetime(value)
    except (TypeError, ValueError, IndexError, OverflowError):
        parsed = None
    if parsed is None:
        try:
            parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
        except ValueError:
            return ""
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def element_text(node):
    return "".join(node.itertext()).strip()


def first_text(node, names):
    wanted = set(names)
    for child in list(node):
        if local_name(child.tag) in wanted:
            text = element_text(child)
            if text:
                return text
    return ""


IMAGE_EXT = re.compile(r"\.(?:jpe?g|png|webp|gif|avif)(?:$|\?)", re.I)
SKIP_IMAGE = re.compile(
    r"(?:^|[^\w])(?:pixel|spacer|1x1|tracking|badge|sprite|logo|icon|avatar|emoji)(?:[^\w]|$)",
    re.I,
)
# A card on a sharp screen is about 1200 device pixels wide. Below this, fetch again.
MIN_SHARP_WIDTH = 1000
_BBC_WIDTH = re.compile(
    r"(https://ichef\.bbci\.co\.uk/(?:ace/standard|ace/branded_news|ace/branded_sport|news)/)(\d+)(/)"
)


def larger_image_url(url):
    """Ask the same newsroom for a larger rendition of a picture it already sent."""
    url = (url or "").strip()
    if not url:
        return ""

    def bbc(match):
        width = int(match.group(2))
        if width >= 1600:
            return match.group(0)
        return f"{match.group(1)}2048{match.group(3)}"

    upgraded = _BBC_WIDTH.sub(bbc, url, count=1)
    if upgraded != url:
        return upgraded

    def query_width(match):
        if int(match.group(2)) >= 1600:
            return match.group(0)
        return f"{match.group(1)}w=2000"

    return re.sub(r"([?&])w=(\d+)", query_width, url, count=1)


def absolute_url(url, base):
    url = html.unescape((url or "").strip())
    if url.startswith("//"):
        url = "https:" + url
    if url.startswith("/"):
        url = urljoin(base, url)
    if not url.startswith("http"):
        return ""
    return url


def item_image(node, feed_url):
    """Largest story picture declared on the feed item."""
    scored = []
    for child in node.iter():
        name = local_name(child.tag)
        remote = (child.get("url") or child.get("href") or "").strip()
        if name in {"content", "thumbnail", "enclosure"} and remote:
            medium = (child.get("medium") or "").lower()
            kind = (child.get("type") or "").lower()
            if name == "enclosure" and kind and not kind.startswith("image"):
                continue
            if medium and medium != "image":
                continue
            if kind and not kind.startswith("image") and not IMAGE_EXT.search(remote):
                continue
            try:
                width = int(child.get("width") or 0)
            except ValueError:
                width = 0
            scored.append((width, absolute_url(remote, feed_url)))
        if name in {"description", "encoded", "summary", "content"}:
            raw = ET.tostring(child, encoding="unicode")
            for src in re.findall(r"""<img[^>]+src=["']([^"']+)""", raw, re.I):
                scored.append((80, absolute_url(src, feed_url)))
    scored = [(width, url) for width, url in scored if url and not SKIP_IMAGE.search(url)]
    if not scored:
        return ""
    scored.sort(key=lambda pair: pair[0], reverse=True)
    return scored[0][1]


def item_description(node):
    chunks = []
    for child in list(node):
        if local_name(child.tag) in {"description", "summary", "subtitle", "encoded", "content"}:
            chunks.append(strip_html(ET.tostring(child, encoding="unicode")))
    best = max(chunks, key=len, default="")
    return clip(best, 1500)


def item_link(node, feed_url):
    for child in list(node):
        if local_name(child.tag) != "link":
            continue
        href = (child.get("href") or "").strip()
        rel = (child.get("rel") or "alternate").strip()
        text = element_text(child)
        if href.startswith("http") and rel in {"alternate", ""}:
            return href
        if text.startswith("http"):
            return text
    for child in list(node):
        if local_name(child.tag) != "link":
            continue
        href = (child.get("href") or "").strip()
        if href.startswith("http"):
            return href
    guid = first_text(node, ["guid", "id"])
    if guid.startswith("http"):
        return guid
    rough = first_text(node, ["link"])
    if rough.startswith("/"):
        return urljoin(feed_url, rough)
    return ""


def language_of(title):
    if re.search(r"[\u4e00-\u9fff]", title or ""):
        return "zh"
    return "en"


def parse_xml(raw):
    try:
        return ET.fromstring(raw)
    except ET.ParseError:
        cleaned = re.sub(br"[\x00-\x08\x0b\x0c\x0e-\x1f]", b"", raw)
        return ET.fromstring(cleaned)


def iter_items(root):
    kind = local_name(root.tag).lower()
    if kind == "rss":
        channel = next((child for child in root if local_name(child.tag) == "channel"), None)
        if channel is None:
            return []
        return [child for child in channel if local_name(child.tag) == "item"]
    if kind == "feed":
        return [child for child in root if local_name(child.tag) == "entry"]
    if kind == "rdf":
        return [child for child in root if local_name(child.tag) == "item"]
    return []


def fetch_bytes(url):
    request = urllib.request.Request(
        url,
        headers={
            "User-Agent": UA,
            "Accept": "application/rss+xml, application/atom+xml, application/xml, text/xml, */*",
            "Accept-Language": "en-US,en;q=0.9,zh;q=0.8",
        },
    )
    with urllib.request.urlopen(request, timeout=25) as response:
        raw = response.read(MAX_BYTES + 1)
        final_url = response.geturl()
        content_type = response.headers.get("content-type", "")
    if len(raw) > MAX_BYTES:
        raise ValueError("feed is too large")
    if raw[:2] == b"\x1f\x8b":
        import gzip

        raw = gzip.decompress(raw)
    return raw, final_url, content_type


def load_feed(feed):
    last_error = None
    raw = b""
    for attempt in range(2):
        try:
            raw, _final, content_type = fetch_bytes(feed["url"])
            last_error = None
            break
        except urllib.error.HTTPError as exc:
            last_error = exc
            if exc.code >= 500 and attempt == 0:
                continue
            raise
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            last_error = exc
            if attempt == 0:
                continue
            raise
    if last_error:
        raise last_error
    if content_type.lower().startswith("text/html"):
        raise ValueError("response is HTML, not a feed")
    root = parse_xml(raw)
    items = []
    seen = set()
    for node in iter_items(root):
        title = clip(strip_html(first_text(node, ["title"])), 300)
        link = item_link(node, feed["url"])
        if not title or not link or not link.startswith("http"):
            continue
        url = normalize_url(urljoin(feed["url"], link))
        if url in seen:
            continue
        seen.add(url)
        description = item_description(node)
        published = parse_date(
            first_text(node, ["pubDate", "published", "date", "updated"])
        )
        items.append(
            {
                "id": story_id(url),
                "url": url,
                "title": title,
                "summary": "",
                "facts": [],
                "insight": "",
                "description": description,
                "image_url": item_image(node, feed["url"]),
                "image": "",
                "publisher": feed["publisher"],
                "topic": feed["topic"],
                "published": published,
                "language": language_of(title),
                "feed_url": feed["url"],
            }
        )
    items.sort(key=lambda item: item["published"], reverse=True)
    return items[:PER_FEED]


def load_json(path, default):
    if not path.exists():
        return default
    return json.loads(path.read_text(encoding="utf-8"))


IMAGE_DIR = DATA / "images"


def sniff_image(raw, content_type):
    if raw.startswith(b"\xff\xd8"):
        return ".jpg"
    if raw.startswith(b"\x89PNG"):
        return ".png"
    if raw.startswith(b"GIF8"):
        return ".gif"
    if len(raw) >= 12 and raw[:4] == b"RIFF" and raw[8:12] == b"WEBP":
        return ".webp"
    if len(raw) >= 12 and raw[4:8] == b"ftyp" and raw[8:12] in {b"avif", b"avis"}:
        return ".avif"
    kind = (content_type or "").split(";", 1)[0].strip().lower()
    return {
        "image/jpeg": ".jpg",
        "image/jpg": ".jpg",
        "image/png": ".png",
        "image/webp": ".webp",
        "image/gif": ".gif",
        "image/avif": ".avif",
    }.get(kind, "")


def fetch_page(url):
    """Return the story picture URL and a short plain-text excerpt."""
    request = urllib.request.Request(
        url,
        headers={
            "User-Agent": UA,
            "Accept": "text/html,application/xhtml+xml",
            "Accept-Language": "en-US,en;q=0.9,zh;q=0.8",
        },
    )
    with urllib.request.urlopen(request, timeout=20) as response:
        raw = response.read(450_000)
        final = response.geturl()
    text = raw.decode("utf-8", "replace")
    image = ""
    patterns = (
        r'<meta[^>]+property=["\']og:image(?::secure_url)?["\'][^>]*content=["\']([^"\']+)',
        r'<meta[^>]+content=["\']([^"\']+)["\'][^>]*property=["\']og:image(?::secure_url)?["\']',
        r'<meta[^>]+name=["\']twitter:image(?::src)?["\'][^>]*content=["\']([^"\']+)',
        r'<meta[^>]+content=["\']([^"\']+)["\'][^>]*name=["\']twitter:image(?::src)?["\']',
    )
    for pattern in patterns:
        match = re.search(pattern, text, re.I)
        if not match:
            continue
        image = absolute_url(match.group(1), final)
        if image and not SKIP_IMAGE.search(image):
            break
        image = ""
    body = re.sub(r"(?is)<(script|style|noscript|svg|nav|footer|form)\b.*?</\1>", " ", text)
    body = re.sub(r"(?is)<head\b.*?</head>", " ", body)
    return image, clip(strip_html(body), 2500)


def image_width(path):
    """Pixel width, or 0 when the file is not a picture we can measure."""
    try:
        data = path.read_bytes()
    except OSError:
        return 0
    if data.startswith(b"\x89PNG") and len(data) >= 24:
        return struct.unpack(">II", data[16:24])[0]
    if data.startswith(b"GIF8") and len(data) >= 10:
        return struct.unpack("<HH", data[6:10])[0]
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        if data[12:16] == b"VP8X" and len(data) >= 30:
            return 1 + int.from_bytes(data[24:27], "little")
        if data[12:16] == b"VP8 " and len(data) >= 30:
            return struct.unpack("<H", data[26:28])[0] & 0x3FFF
        if data[12:16] == b"VP8L" and len(data) >= 25:
            return (int.from_bytes(data[21:25], "little") & 0x3FFF) + 1
    if data.startswith(b"\xff\xd8"):
        index = 2
        while index < len(data) - 8:
            if data[index] != 0xFF:
                index += 1
                continue
            marker = data[index + 1]
            if marker in (0xC0, 0xC1, 0xC2):
                return struct.unpack(">H", data[index + 7 : index + 9])[0]
            if index + 4 > len(data):
                break
            segment = struct.unpack(">H", data[index + 2 : index + 4])[0]
            index += 2 + segment
    return 0


def local_image_file(story_id):
    if not re.fullmatch(r"[0-9a-f]{16}", story_id or ""):
        return None
    files = [path for path in IMAGE_DIR.glob(story_id + ".*") if path.is_file() and path.stat().st_size > 800]
    if not files:
        return None
    return max(files, key=image_width)


def download_image(story_id, url, referer):
    IMAGE_DIR.mkdir(parents=True, exist_ok=True)
    current = local_image_file(story_id)
    if current and image_width(current) >= MIN_SHARP_WIDTH:
        return "/images/" + current.name
    request = urllib.request.Request(
        url,
        headers={
            "User-Agent": UA,
            "Accept": "image/jpeg,image/png,image/webp,image/*;q=0.8",
            "Referer": referer or url,
        },
    )
    with urllib.request.urlopen(request, timeout=20) as response:
        raw = response.read(2_500_001)
        content_type = response.headers.get("content-type", "")
    if len(raw) < 800 or len(raw) > 2_500_000:
        return ""
    extension = sniff_image(raw, content_type)
    if not extension:
        return ""
    path = IMAGE_DIR / f"{story_id}{extension}"
    temporary = path.with_suffix(path.suffix + ".part")
    temporary.write_bytes(raw)
    new_width = image_width(temporary)
    old_width = image_width(current) if current else 0
    if current and new_width <= old_width:
        temporary.unlink(missing_ok=True)
        return "/images/" + current.name
    if current and current != path and current.exists():
        current.unlink()
    temporary.replace(path)
    return "/images/" + path.name


def _attach_single_image(story, excerpt_path=None):
    title = (story.get("title") or "")[:70]
    current = local_image_file(story.get("id") or "")
    if current and image_width(current) >= MIN_SHARP_WIDTH and not excerpt_path:
        story["image"] = "/images/" + current.name
        print(f"KEEP  {story['image']} {image_width(current)}px {title}")
        return None
    candidates = []
    feed_image = larger_image_url(story.get("image_url") or "")
    if feed_image:
        candidates.append(feed_image)
    page_image = ""
    excerpt = ""
    if excerpt_path or not current or image_width(current) < MIN_SHARP_WIDTH:
        try:
            page_image, excerpt = fetch_page(story.get("url") or "")
        except Exception as exc:
            print(f"PAGE  {title}: {exc}", file=sys.stderr)
        page_image = larger_image_url(page_image)
        if page_image and page_image not in candidates:
            candidates.append(page_image)
    if candidates:
        story["image_url"] = candidates[0]
    excerpt_row = None
    if excerpt_path:
        excerpt_row = {
            "id": story.get("id"),
            "title": story.get("title"),
            "publisher": story.get("publisher"),
            "url": story.get("url"),
            "description": story.get("description") or "",
            "excerpt": excerpt,
        }
    saved = ""
    for remote in candidates:
        try:
            saved = download_image(story["id"], remote, story.get("url") or remote)
        except Exception as exc:
            print(f"IMG   {title}: {exc}", file=sys.stderr)
            saved = ""
        current = local_image_file(story.get("id") or "")
        if current and image_width(current) >= MIN_SHARP_WIDTH:
            story["image_url"] = remote
            saved = "/images/" + current.name
            break
    if not saved and current:
        story["image"] = "/images/" + current.name
        print(f"KEEP  {story['image']} {image_width(current)}px {title}")
        return excerpt_row
    if not saved:
        print(f"NOIMG {title}")
        return excerpt_row
    story["image"] = saved
    print(f"IMG   {saved} {image_width(IMAGE_DIR / Path(saved).name)}px {title}")
    return excerpt_row


def attach_front_images(stories, excerpt_path=None, max_workers=6):
    """Save a local picture for each front-page story in parallel. Keep existing files."""
    from rank import flat_front_page

    front = {story.get("id") for story in flat_front_page(stories)}
    targets = [story for story in stories if story.get("id") in front]
    excerpts = []
    if max_workers <= 1 or len(targets) <= 1:
        for story in targets:
            row = _attach_single_image(story, excerpt_path=excerpt_path)
            if row is not None:
                excerpts.append(row)
    else:
        with ThreadPoolExecutor(max_workers=min(max_workers, len(targets))) as pool:
            futures = [pool.submit(_attach_single_image, story, excerpt_path) for story in targets]
            for fut in futures:
                row = fut.result()
                if row is not None:
                    excerpts.append(row)
    if excerpt_path:
        Path(excerpt_path).write_text(
            json.dumps(excerpts, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
        print(f"Wrote excerpts to {excerpt_path}")


def prune_unused_images(stories, image_dir=None):
    """Delete cached image files whose 16-hex story id is no longer in stories."""
    directory = image_dir or IMAGE_DIR
    if not directory.exists():
        return 0
    active_ids = {story.get("id") for story in stories if story.get("id")}
    removed = 0
    for path in directory.iterdir():
        if not path.is_file() or path.name.startswith("."):
            continue
        stem = path.stem
        if not re.fullmatch(r"[0-9a-f]{16}", stem):
            continue
        if stem not in active_ids:
            try:
                path.unlink()
                removed += 1
            except OSError:
                pass
    return removed


def save_stories(stories):
    payload = {
        "updated": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "stories": stories,
    }
    DATA.mkdir(parents=True, exist_ok=True)
    temporary = STORIES_PATH.with_suffix(".json.tmp")
    temporary.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    temporary.replace(STORIES_PATH)
    return payload


def merge_story(by_url, item):
    key = item["url"]
    old = by_url.get(key)
    if old:
        old_rank = TOPIC_RANK.get(old.get("topic"), 9)
        new_rank = TOPIC_RANK.get(item.get("topic"), 9)
        if new_rank > old_rank:
            return
        if new_rank == old_rank and item.get("topic") != old.get("topic"):
            return
        item["summary"] = (old.get("summary") or "").strip()
        item["insight"] = (old.get("insight") or "").strip()
        item["why"] = (old.get("why") or "").strip()
        item["facts"] = old.get("facts") or []
        item["compare"] = old.get("compare") or []
        for field in ("plain", "plain_zh", "why_zh"):
            item[field] = (old.get(field) or "").strip()
        item["facts_zh"] = old.get("facts_zh") or []
        if not item.get("image_url"):
            item["image_url"] = old.get("image_url") or ""
        if old.get("image") and item.get("image_url") == (old.get("image_url") or ""):
            item["image"] = old.get("image") or ""
    by_url[key] = item


def main(max_workers=8, prune_images=True):
    feeds = load_json(FEEDS_PATH, [])
    previous = load_json(STORIES_PATH, {"stories": []})
    by_url = {}
    for story in previous.get("stories") or []:
        url = story.get("url")
        if not url:
            continue
        story = dict(story)
        story["url"] = normalize_url(url)
        story["id"] = story_id(story["url"])
        story["summary"] = (story.get("summary") or "").strip()
        by_url[story["url"]] = story

    worked = []
    failed = []
    seen = set()
    successful_feeds = set()

    def _fetch_one(index, feed):
        try:
            return index, feed, load_feed(feed), None
        except Exception as exc:
            return index, feed, None, exc

    results = []
    if max_workers <= 1 or len(feeds) <= 1:
        results = [_fetch_one(i, feed) for i, feed in enumerate(feeds)]
    else:
        with ThreadPoolExecutor(max_workers=min(max_workers, len(feeds))) as pool:
            futures = [pool.submit(_fetch_one, i, feed) for i, feed in enumerate(feeds)]
            for fut in as_completed(futures):
                results.append(fut.result())
        results.sort(key=lambda row: row[0])

    for _index, feed, items, exc in results:
        name = f"{feed.get('publisher')} ({feed.get('topic')})"
        if exc is not None:
            failed.append(f"{name}: {exc}")
            print(f"FAIL  {name}: {exc}", file=sys.stderr)
            continue
        if not items:
            failed.append(f"{name}: feed returned no stories")
            print(f"FAIL  {name}: feed returned no stories", file=sys.stderr)
            continue
        successful_feeds.add(feed["url"])
        worked.append(f"{name}: {len(items)}")
        print(f"OK    {name}: {len(items)}")
        for item in items:
            seen.add(item["url"])
            merge_story(by_url, item)

    kept = []
    for story in by_url.values():
        feed_url = story.get("feed_url")
        if feed_url in successful_feeds and story["url"] not in seen:
            continue
        kept.append(story)
    kept.sort(key=lambda story: story.get("published") or "", reverse=True)
    attach_front_images(kept, max_workers=min(max_workers, 6))
    save_stories(kept)

    if prune_images:
        pruned = prune_unused_images(kept)
        if pruned:
            print(f"Pruned {pruned} unused cached image(s).")

    print(f"Saved {len(kept)} stories to {STORIES_PATH}")
    print("Worked: " + ("; ".join(worked) if worked else "none"))
    print("Failed: " + ("; ".join(failed) if failed else "none"))
    if not kept:
        print("No stories saved.", file=sys.stderr)
        return 1
    return 0


def images_only(excerpt_path=None, max_workers=6):
    payload = load_json(STORIES_PATH, {"stories": []})
    stories = payload.get("stories") or []
    attach_front_images(stories, excerpt_path=excerpt_path, max_workers=max_workers)
    save_stories(stories)
    print(f"Saved {len(stories)} stories to {STORIES_PATH}")
    return 0 if stories else 1


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Fetch RSS feeds and cache front-page images for DESK.")
    parser.add_argument("--images", action="store_true", help="Refresh front-page images only")
    parser.add_argument("--excerpts", default="", help="Write front-page plain-text excerpts JSON to path")
    parser.add_argument("--workers", type=int, default=8, help="Concurrent worker threads (default: 8)")
    parser.add_argument("--no-prune", action="store_true", help="Skip deleting unused cached images")
    cli = parser.parse_args()
    if cli.images:
        sys.exit(images_only(cli.excerpts or None, max_workers=max(1, cli.workers)))
    sys.exit(main(max_workers=max(1, cli.workers), prune_images=not cli.no_prune))
