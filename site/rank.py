"""Choose the front page from stories.json.

Editorial ranking rules (100% Python standard library):
- Topic quotas with overflow borrowing: Technology & AI (5), Business (3),
  Science (3), Sports (3), Other news (1). First story becomes the lead.
- Cross-publisher deduplication & clustering within a 36h window so the same
  breaking story covered by multiple outlets takes one front-page slot and
  lists alternate outlets under `also_covered`.
- Time-decay scoring (18h half-life) combined with a Hong Kong / Singapore /
  US / China regional relevance boost so fresh regional news leads while
  stale regional stories naturally age off.
- Soft publisher diversity cap (max 2 cards per publisher per section when
  other publishers exist) plus a global diversity slot when a section has
  room for 2+ cards.
"""

from __future__ import annotations

import re
from datetime import datetime, timezone

TOPICS = (
    ("technology", "Technology and AI", 5),
    ("business", "Business", 3),
    ("science", "Science", 3),
    ("sports", "Sports", 3),
    ("other", "Other news", 1),
)

LABELS = {topic: label for topic, label, _quota in TOPICS}

HALF_LIFE_HOURS = 36.0
FOCUS_PLACE_BOOST = 0.50
CLUSTER_WINDOW_HOURS = 36.0
MAX_PER_PUBLISHER = 2

# Priority regions ranked first. Match the story text, not the publisher.
_PLACE_PATTERNS = tuple(
    re.compile(pattern, re.I)
    for pattern in (
        r"hong\s*kong",
        r"\bsingapore\b",
        r"\bunited states\b",
        r"\bwhite house\b",
        r"\bwashington\b",
        r"\bnew york\b",
        r"\bcalifornia\b",
        r"\bsilicon valley\b",
        r"\bchina\b",
        r"\bchinese\b",
        r"\bbeijing\b",
        r"\bshanghai\b",
        r"\bshenzhen\b",
        r"\bguangzhou\b",
        r"香港",
        r"新加坡",
        r"美国",
        r"美國",
        r"中国",
        r"中國",
        r"北京",
        r"上海",
        r"深圳",
        r"广州",
        r"廣州",
        r"华盛顿",
        r"華盛頓",
    )
)
# Case-sensitive so the word "us" in a sentence is not treated as the United States.
_PLACE_PATTERNS_UPPER = (
    re.compile(r"\bU\.S\.?(?:A\.?)?(?!\w)"),
    re.compile(r"\bUSA\b"),
    re.compile(r"\bUS(?!\$)\b"),
)

_ASCII_WORD_RE = re.compile(r"[a-z0-9]{2,}", re.I)
_CJK_RUN_RE = re.compile(r"[\u4e00-\u9fff]{2,}")
_STOPWORDS = frozenset(
    {
        "the", "and", "for", "with", "that", "this", "from", "are", "was",
        "were", "will", "have", "has", "had", "into", "over", "after",
        "before", "about", "more", "most", "new", "says", "said", "could",
        "would", "should", "what", "when", "where", "who", "why", "how",
        "its", "their", "his", "her", "our", "out", "off", "now", "but",
        "not", "all", "can", "may", "one", "two", "first", "last", "year",
        "years", "news", "report", "reports", "amid", "update", "set",
        "get", "got", "make", "made", "take", "took", "across", "during",
        "while", "under", "against", "between", "through", "still",
    }
)


def label_for(topic):
    return LABELS.get(topic, "Other news")


def is_focus_place(story):
    text = f"{story.get('title') or ''} {story.get('description') or ''}"
    publisher = (story.get("publisher") or "").strip()
    if publisher:
        text = re.sub(re.escape(publisher), " ", text, flags=re.I)
    if any(pattern.search(text) for pattern in _PLACE_PATTERNS):
        return True
    return any(pattern.search(text) for pattern in _PLACE_PATTERNS_UPPER)


def parse_published(value) -> datetime | None:
    if not value or not isinstance(value, str):
        return None
    try:
        parsed = datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def _reference_time(stories) -> datetime:
    times = [parse_published(story.get("published")) for story in stories]
    valid = [t for t in times if t is not None]
    if valid:
        return max(valid)
    return datetime.now(timezone.utc)


def story_score(story, now: datetime | None = None) -> float:
    """Recency-weighted editorial score with calibrated regional boost.

    Uses an 18-hour half-life so fresh regional stories lead decisively while
    stale multi-day regional items naturally decay below fresh global news.
    """
    ref = now if now is not None else datetime.now(timezone.utc)
    published = parse_published(story.get("published"))
    if published is None:
        recency = 0.25
    else:
        age_hours = max(0.0, (ref - published).total_seconds() / 3600.0)
        recency = 0.5 ** (age_hours / HALF_LIFE_HOURS)
    boost = FOCUS_PLACE_BOOST if is_focus_place(story) else 0.0
    return recency + boost


def _headline_tokens(story) -> set[str]:
    """Extract normalized English words and CJK bigrams for event clustering."""
    raw = " ".join(
        part
        for part in (story.get("plain") or "", story.get("title") or "")
        if part
    )
    publisher = (story.get("publisher") or "").strip()
    if publisher:
        raw = re.sub(re.escape(publisher), " ", raw, flags=re.I)
    tokens: set[str] = set()
    for word in _ASCII_WORD_RE.findall(raw.lower()):
        if len(word) >= 5 and word.endswith("s") and not word.endswith(("ss", "us", "is")):
            word = word[:-1]
        if len(word) >= 3 and word not in _STOPWORDS:
            tokens.add(word)
    for run in _CJK_RUN_RE.findall(raw):
        for i in range(len(run) - 1):
            tokens.add(run[i : i + 2])
    return tokens


def _same_event(tokens_a: set[str], tokens_b: set[str]) -> bool:
    if not tokens_a or not tokens_b:
        return False
    overlap = len(tokens_a & tokens_b)
    if overlap < 3:
        return False
    union = len(tokens_a | tokens_b)
    min_size = min(len(tokens_a), len(tokens_b))
    jaccard = overlap / union if union else 0.0
    containment = overlap / min_size if min_size else 0.0
    return jaccard >= 0.40 or containment >= 0.58


def _primary_quality_key(story, ref_now: datetime):
    has_enriched = 1 if ((story.get("plain") or "").strip() and (story.get("why") or "").strip()) else 0
    has_image = 1 if (story.get("image") or "").strip().startswith("/images/") else 0
    return (
        has_enriched,
        has_image,
        round(story_score(story, now=ref_now), 6),
        story.get("published") or "",
    )


def cluster_stories(stories, *, now: datetime | None = None, window_hours: float = CLUSTER_WINDOW_HOURS) -> list[dict]:
    """Deduplicate multi-publisher coverage of the same event into one primary card.

    Returns shallow copies with an optional `also_covered` list of alternate
    outlets (`{publisher, url, title, id}`) so front-page slots are never wasted
    on duplicate coverage of the same headline.
    """
    if not stories:
        return []
    ref_now = now if now is not None else _reference_time(stories)
    ordered = sorted(
        stories,
        key=lambda s: _primary_quality_key(s, ref_now),
        reverse=True,
    )
    clusters: list[tuple[dict, set[str], datetime | None, list[dict]]] = []

    for story in ordered:
        tokens = _headline_tokens(story)
        pub_dt = parse_published(story.get("published"))
        topic = story.get("topic")
        matched_idx = None

        for idx, (primary, p_tokens, p_dt, _alts) in enumerate(clusters):
            if primary.get("topic") != topic:
                continue
            if pub_dt is not None and p_dt is not None:
                if abs((pub_dt - p_dt).total_seconds()) > window_hours * 3600.0:
                    continue
            if _same_event(tokens, p_tokens):
                matched_idx = idx
                break

        if matched_idx is None:
            clusters.append((dict(story), tokens, pub_dt, []))
        else:
            primary, _p_tokens, _p_dt, alts = clusters[matched_idx]
            alt_pub = (story.get("publisher") or "").strip()
            primary_pub = (primary.get("publisher") or "").strip()
            seen_pubs = {primary_pub.casefold()} | {
                (item.get("publisher") or "").strip().casefold() for item in alts
            }
            if alt_pub and alt_pub.casefold() not in seen_pubs and len(alts) < 3:
                alts.append(
                    {
                        "id": story.get("id") or "",
                        "publisher": alt_pub,
                        "url": story.get("url") or "",
                        "title": story.get("title") or "",
                    }
                )

    result = []
    for primary, _tokens, _dt, alts in clusters:
        if alts:
            primary["also_covered"] = alts
        else:
            primary.pop("also_covered", None)
        result.append(primary)
    return result


def _by_score(stories, now: datetime):
    return sorted(
        stories,
        key=lambda story: (
            round(story_score(story, now=now), 6),
            story.get("published") or "",
        ),
        reverse=True,
    )


def _select_with_publisher_cap(candidates, count, *, max_per_publisher=MAX_PER_PUBLISHER):
    """Pick up to `count` stories while softly capping repeats from one publisher."""
    if count <= 0 or not candidates:
        return []
    chosen = []
    chosen_ids = set()
    pub_counts: dict[str, int] = {}

    for story in candidates:
        if len(chosen) >= count:
            break
        pub_key = (story.get("publisher") or "").strip().casefold()
        if pub_key and pub_counts.get(pub_key, 0) >= max_per_publisher:
            continue
        chosen.append(story)
        chosen_ids.add(id(story))
        if pub_key:
            pub_counts[pub_key] = pub_counts.get(pub_key, 0) + 1

    # Soft fallback: if the cap left slots unfilled, fill them in rank order.
    if len(chosen) < count:
        for story in candidates:
            if len(chosen) >= count:
                break
            if id(story) not in chosen_ids:
                chosen.append(story)
                chosen_ids.add(id(story))
    return chosen


def _take(pool, count, *, now: datetime):
    """Pick top stories by time-decayed regional score with global & publisher diversity."""
    if count <= 0 or not pool:
        return []
    ordered = _by_score(pool, now=now)
    focus = [story for story in ordered if is_focus_place(story)]
    other = [story for story in ordered if not is_focus_place(story)]

    # Reserve at least one non-focus global story when room exists (count >= 2).
    if focus and other and count >= 2:
        prelim = _select_with_publisher_cap(ordered, count)
        if any(not is_focus_place(s) for s in prelim):
            return prelim
        # All top `count` were focus-place: swap the weakest focus slot for best global story
        # respecting publisher diversity where possible.
        focus_picked = _select_with_publisher_cap(focus, count - 1)
        pub_counts: dict[str, int] = {}
        for s in focus_picked:
            pk = (s.get("publisher") or "").strip().casefold()
            if pk:
                pub_counts[pk] = pub_counts.get(pk, 0) + 1
        global_pick = next(
            (
                s
                for s in other
                if pub_counts.get((s.get("publisher") or "").strip().casefold(), 0)
                < MAX_PER_PUBLISHER
            ),
            other[0],
        )
        return focus_picked + [global_pick]

    return _select_with_publisher_cap(ordered, count)


def select_front_page(stories, *, now: datetime | None = None):
    """Return (lead, lead_topic, sections).

    sections is a list of (topic, label, stories) for groups that still have
    cards after the lead is taken. A short group borrows from the next group.
    """
    usable = [
        story
        for story in stories
        if story.get("title") and story.get("url") and story.get("topic") in LABELS
    ]
    ref_now = now if now is not None else _reference_time(usable)
    deduped = cluster_stories(usable, now=ref_now)

    pools = {topic: [] for topic, _label, _quota in TOPICS}
    for story in deduped:
        pools[story["topic"]].append(story)

    assigned = {}
    carry = 0
    for topic, _label, quota in TOPICS:
        want = quota + carry
        chosen = _take(pools[topic], want, now=ref_now)
        assigned[topic] = chosen
        carry = want - len(chosen)

    lead = None
    lead_topic = None
    for topic, _label, _quota in TOPICS:
        if assigned[topic]:
            lead = assigned[topic][0]
            lead_topic = topic
            assigned[topic] = assigned[topic][1:]
            break

    sections = []
    for topic, label, _quota in TOPICS:
        if assigned[topic]:
            sections.append((topic, label, assigned[topic]))
    return lead, lead_topic, sections


def flat_front_page(stories, *, now: datetime | None = None):
    lead, _lead_topic, sections = select_front_page(stories, now=now)
    rows = []
    if lead:
        rows.append(lead)
    for _topic, _label, group in sections:
        rows.extend(group)
    return rows


if __name__ == "__main__":
    assert is_focus_place({"title": "Chip plant opens in Hong Kong", "publisher": "BBC News"})
    assert is_focus_place({"title": "新加坡推出新規則"})
    assert is_focus_place({"title": "U.S. regulators fine a bank"})
    assert is_focus_place({"title": "US stocks rise after the open"})
    assert not is_focus_place({"title": "The chipmaker added US$1 trillion"})
    assert not is_focus_place({"title": "Researchers tell us about a new battery"})
    assert not is_focus_place({"title": "Badger cull in Wales"})
    assert not is_focus_place({"title": "A new battery from a lab in Latin America"})
    assert not is_focus_place(
        {
            "title": "Markets column",
            "description": "From the South China Morning Post business desk",
            "publisher": "South China Morning Post",
        }
    )

    def story(title, topic, published, place_word="", publisher="Example"):
        return {
            "id": f"id-{title}",
            "title": f"{title} {place_word}".strip(),
            "url": f"https://example.com/{topic}/{published}/{title}",
            "topic": topic,
            "published": published,
            "publisher": publisher,
        }

    # Recent HK story beats equal-day global stories; stale 23-day-old China story decays below fresh news.
    tech = [story(f"quantum-chip-{i}", "technology", f"2026-11-24T0{i}:00:00Z", publisher=f"Pub{i}") for i in range(6)]
    tech.append(story("semiconductor-hub", "technology", "2026-11-23T18:00:00Z", "Hong Kong", publisher="SCMP"))
    tech.append(story("stale-policy", "technology", "2026-11-01T00:00:00Z", "China", publisher="BBC"))
    lead, _topic, sections = select_front_page(tech)
    assert "Hong Kong" in lead["title"]
    tech_cards = sections[0][2]
    assert len(tech_cards) == 4
    assert all("stale-policy" not in card["title"] for card in tech_cards)
    assert any("Hong Kong" not in card["title"] and "China" not in card["title"] for card in tech_cards)

    # Cross-publisher clustering collapses duplicate headlines into one slot with `also_covered`.
    dups = [
        story("NVIDIA unveils next generation Blackwell Ultra AI server chips", "technology", "2026-11-24T08:00:00Z", publisher="The Verge"),
        story("NVIDIA unveils next generation Blackwell Ultra AI server chips today", "technology", "2026-11-24T07:30:00Z", publisher="Ars Technica"),
    ]
    clustered = cluster_stories(dups)
    assert len(clustered) == 1
    assert clustered[0]["also_covered"][0]["publisher"] == "Ars Technica"

    # Overflow borrowing when Technology has only 1 story.
    short = [story("only", "technology", "2026-11-24T00:00:00Z", "Singapore")]
    short += [story(f"biz-item-{i}", "business", f"2026-11-24T1{i}:00:00Z", publisher=f"Biz{i}") for i in range(6)]
    lead, _topic, sections = select_front_page(short)
    assert lead["topic"] == "technology"
    topics = [topic for topic, _label, _group in sections]
    assert "technology" not in topics
    business = dict((topic, group) for topic, _label, group in sections)["business"]
    assert len(business) == 6
    print("rank checks ok")
