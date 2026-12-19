"""Choose the front page from stories.json."""

import re

TOPICS = (
    ("technology", "Technology and AI", 5),
    ("business", "Business", 3),
    ("science", "Science", 3),
    ("sports", "Sports", 3),
    ("other", "Other news", 1),
)

LABELS = {topic: label for topic, label, _quota in TOPICS}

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
        r"擐葛",
        r"?啣???,
        r"蝢",
        r"蝢?",
        r"銝剖",
        r"銝剖?",
        r"?漪",
        r"銝絲",
        r"瘛勗",
        r"撟踹?",
        r"撱??",
        r"??憿?,
        r"?舐???,
    )
)
# Case-sensitive so the word "us" in a sentence is not treated as the United States.
_PLACE_PATTERNS_UPPER = (
    re.compile(r"\bU\.S\.?(?:A\.?)?(?!\w)"),
    re.compile(r"\bUSA\b"),
    re.compile(r"\bUS(?!\$)\b"),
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


def _by_date_then_place(stories):
    dated = sorted(stories, key=lambda story: story.get("published") or "", reverse=True)
    dated.sort(key=lambda story: 0 if is_focus_place(story) else 1)
    return dated


def _take(pool, count):
    """Keep a story from another place in the group when the group has room."""
    if count <= 0:
        return []
    ordered = _by_date_then_place(pool)
    focus = [story for story in ordered if is_focus_place(story)]
    other = [story for story in ordered if not is_focus_place(story)]
    if focus and other and count >= 2:
        focus_count = min(len(focus), count - 1)
        chosen = focus[:focus_count]
        chosen.extend(other[: count - len(chosen)])
        if len(chosen) < count:
            chosen.extend(focus[focus_count : focus_count + (count - len(chosen))])
        return chosen
    return ordered[:count]


def select_front_page(stories):
    """Return (lead, sections).

    sections is a list of (topic, label, stories) for groups that still have
    cards after the lead is taken. A short group borrows from the next group.
    """
    usable = [
        story
        for story in stories
        if story.get("title") and story.get("url") and story.get("topic") in LABELS
    ]
    pools = {topic: [] for topic, _label, _quota in TOPICS}
    for story in usable:
        pools[story["topic"]].append(story)

    assigned = {}
    carry = 0
    for topic, _label, quota in TOPICS:
        want = quota + carry
        chosen = _take(pools[topic], want)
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


def flat_front_page(stories):
    lead, _lead_topic, sections = select_front_page(stories)
    rows = []
    if lead:
        rows.append(lead)
    for _topic, _label, group in sections:
        rows.extend(group)
    return rows


if __name__ == "__main__":
    assert is_focus_place({"title": "Chip plant opens in Hong Kong", "publisher": "BBC News"})
    assert is_focus_place({"title": "?啣??⊥?箸閬?"})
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

    def story(title, topic, published, place_word=""):
        return {
            "title": f"{title} {place_word}".strip(),
            "url": f"https://example.com/{topic}/{published}/{title}",
            "topic": topic,
            "published": published,
            "publisher": "Example",
        }

    tech = [story(f"t{i}", "technology", f"2026-11-24T0{i}:00:00Z") for i in range(6)]
    tech.append(story("hk", "technology", "2026-11-23T00:00:00Z", "Hong Kong"))
    tech.append(story("old-hk", "technology", "2026-11-01T00:00:00Z", "China"))
    lead, _topic, sections = select_front_page(tech)
    assert "Hong Kong" in lead["title"]
    tech_cards = sections[0][2]
    assert len(tech_cards) == 4
    assert any("Hong Kong" not in card["title"] and "China" not in card["title"] for card in tech_cards)
    assert tech_cards[-1]["title"].startswith("t")

    short = [story("only", "technology", "2026-11-24T00:00:00Z", "Singapore")]
    short += [story(f"b{i}", "business", f"2026-11-24T1{i}:00:00Z") for i in range(6)]
    lead, _topic, sections = select_front_page(short)
    assert lead["topic"] == "technology"
    topics = [topic for topic, _label, _group in sections]
    assert "technology" not in topics
    business = dict((topic, group) for topic, _label, group in sections)["business"]
    assert len(business) == 6
    print("rank checks ok")
