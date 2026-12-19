"""Zero-dependency local LLM editorial enricher for DESK.

Reads site/data/stories.json, selects unenriched front-page stories (or all
matching stories), calls any local Ollama / vLLM / OpenAI-compatible endpoint
using Python's standard library only, validates grounded figures against source
text, and writes bilingual (EN + Traditional Chinese) fields atomically.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
import urllib.error
import urllib.request
from pathlib import Path

from rank import flat_front_page
from refresh import STORIES_PATH, load_json, save_stories

DEFAULT_API_BASE = "http://127.0.0.1:11434/v1"
DEFAULT_MODEL = "qwen2.5:7b"

SYSTEM_PROMPT = """You are a concise, strict bilingual news editor for DESK.
Write plain, active-voice sentences (short, one idea each, zero hype).
Respond with a single JSON object matching this exact schema:
{
  "plain": "Short plain-language English headline (<= 110 chars)",
  "plain_zh": "Concise Traditional Chinese (Hong Kong) headline",
  "why": "One clear English sentence on why the story matters",
  "why_zh": "One clear Traditional Chinese sentence on why the story matters",
  "compare": [
    {
      "value": "Exact figure from the source text (e.g. '42%', '$1.2B', '3x')",
      "label": "Short English context of what the figure measures",
      "value_zh": "Exact figure in Traditional Chinese",
      "label_zh": "Short Traditional Chinese context"
    }
  ],
  "facts": ["Grounded English bullet fact 1", "Grounded English bullet fact 2"],
  "facts_zh": ["Grounded Traditional Chinese fact 1", "Grounded Traditional Chinese fact 2"]
}

Hard rules:
- Use ONLY facts and numbers explicitly present in the provided source title/description.
- If the source contains no concrete numbers, return "compare": []. NEVER invent figures or write "No figure".
- Keep at most 3 compare items and at most 4 facts.
- Use Hong Kong Traditional Chinese (繁體中文), never Simplified Chinese.
- Return valid JSON only (no markdown fences, no commentary).
"""

_NUMBER_TOKEN = re.compile(r"\d+(?:[.,]\d+)?")


def _extract_numbers(text: str) -> set[str]:
    """Extract normalized numeric tokens so we can verify grounded compare figures."""
    tokens = set()
    for match in _NUMBER_TOKEN.findall(text or ""):
        normalized = match.replace(",", "")
        tokens.add(normalized)
        if "." in normalized:
            stripped = normalized.rstrip("0").rstrip(".")
            if stripped:
                tokens.add(stripped)
    return tokens


def extract_json_object(raw_text: str) -> dict:
    """Parse a JSON object from raw model output, tolerating code fences."""
    text = (raw_text or "").strip()
    if text.startswith("```"):
        text = re.sub(r"^```(?:json)?\s*", "", text, flags=re.I)
        text = re.sub(r"\s*```$", "", text)
    start = text.find("{")
    end = text.rfind("}")
    if start == -1 or end == -1 or end <= start:
        raise ValueError("No JSON object found in LLM response")
    parsed = json.loads(text[start : end + 1])
    if not isinstance(parsed, dict):
        raise ValueError("LLM response JSON is not an object")
    return parsed


def validate_enrichment(candidate: dict, source_text: str) -> dict:
    """Sanitize and ground-check model output against source text."""
    source_nums = _extract_numbers(source_text)

    def clean_str(key: str, limit: int) -> str:
        val = " ".join(str(candidate.get(key) or "").split()).strip()
        return val[:limit]

    def clean_list(key: str, max_items: int = 4, limit: int = 240) -> list[str]:
        raw = candidate.get(key)
        if not isinstance(raw, list):
            return []
        out = []
        for item in raw:
            text = " ".join(str(item or "").split()).strip()
            if text:
                out.append(text[:limit])
            if len(out) >= max_items:
                break
        return out

    grounded_compare = []
    raw_compare = candidate.get("compare")
    if isinstance(raw_compare, list):
        for row in raw_compare:
            if not isinstance(row, dict):
                continue
            value = " ".join(str(row.get("value") or "").split()).strip()[:40]
            label = " ".join(str(row.get("label") or "").split()).strip()[:100]
            if not value or not label or value.casefold() == "no figure":
                continue
            val_nums = _extract_numbers(value)
            # Require at least one numeric token and verify every digit sequence appears in source
            if not val_nums or not val_nums.issubset(source_nums):
                continue
            value_zh = " ".join(str(row.get("value_zh") or value).split()).strip()[:40]
            label_zh = " ".join(str(row.get("label_zh") or label).split()).strip()[:100]
            grounded_compare.append(
                {
                    "value": value,
                    "label": label,
                    "value_zh": value_zh,
                    "label_zh": label_zh,
                }
            )
            if len(grounded_compare) >= 3:
                break

    facts = clean_list("facts", max_items=4)
    facts_zh = clean_list("facts_zh", max_items=4)

    return {
        "plain": clean_str("plain", 140),
        "plain_zh": clean_str("plain_zh", 120),
        "why": clean_str("why", 320),
        "why_zh": clean_str("why_zh", 280),
        "compare": grounded_compare,
        "facts": facts,
        "facts_zh": facts_zh,
    }


def build_user_prompt(story: dict) -> str:
    parts = [
        f"Publisher: {story.get('publisher') or 'Unknown'}",
        f"Topic: {story.get('topic') or 'other'}",
        f"Title: {story.get('title') or ''}",
    ]
    desc = (story.get("description") or "").strip()
    if desc:
        parts.append(f"Description: {desc}")
    return "\n".join(parts)


def call_openai_compatible(
    *,
    api_base: str,
    model: str,
    api_key: str,
    user_prompt: str,
    timeout: int = 90,
) -> str:
    endpoint = api_base.rstrip("/") + "/chat/completions"
    payload = {
        "model": model,
        "temperature": 0.2,
        "messages": [
            {"role": "system", "content": SYSTEM_PROMPT},
            {"role": "user", "content": user_prompt},
        ],
    }
    headers = {
        "Content-Type": "application/json",
        "Accept": "application/json",
    }
    if api_key:
        headers["Authorization"] = f"Bearer {api_key}"
    request = urllib.request.Request(
        endpoint,
        data=json.dumps(payload).encode("utf-8"),
        headers=headers,
        method="POST",
    )
    with urllib.request.urlopen(request, timeout=timeout) as response:
        body = json.loads(response.read().decode("utf-8"))
    choices = body.get("choices") or []
    if not choices:
        raise ValueError("LLM response contained no choices")
    message = choices[0].get("message") or {}
    return str(message.get("content") or "")


def needs_enrichment(story: dict, *, force: bool = False) -> bool:
    if force:
        return True
    return not (story.get("plain") or "").strip() or not (story.get("why") or "").strip()


def select_targets(stories: list[dict], *, only_front: bool, force: bool, limit: int) -> list[dict]:
    pool = flat_front_page(stories) if only_front else stories
    targets = [story for story in pool if needs_enrichment(story, force=force)]
    if limit > 0:
        return targets[:limit]
    return targets


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Enrich DESK stories with bilingual plain-language summaries using a local or OpenAI-compatible LLM."
    )
    parser.add_argument(
        "--stories",
        type=Path,
        default=STORIES_PATH,
        help="Path to stories.json (default: site/data/stories.json)",
    )
    parser.add_argument(
        "--api-base",
        default=os.environ.get("DESK_LLM_BASE_URL", DEFAULT_API_BASE),
        help="OpenAI-compatible base URL (default: http://127.0.0.1:11434/v1 for local Ollama)",
    )
    parser.add_argument(
        "--model",
        default=os.environ.get("DESK_LLM_MODEL", DEFAULT_MODEL),
        help="Model identifier (default: qwen2.5:7b)",
    )
    parser.add_argument(
        "--api-key",
        default=os.environ.get("DESK_LLM_API_KEY", ""),
        help="Optional Bearer token (not needed for local Ollama)",
    )
    parser.add_argument(
        "--all",
        action="store_true",
        help="Enrich all unenriched stories instead of only front-page stories",
    )
    parser.add_argument("--force", action="store_true", help="Re-enrich stories even if already populated")
    parser.add_argument("--limit", type=int, default=15, help="Max stories to process per run (default: 15)")
    parser.add_argument("--dry-run", action="store_true", help="Show target stories without calling the model")
    args = parser.parse_args(argv)

    payload = load_json(args.stories, {"stories": []})
    stories = payload.get("stories") or []
    targets = select_targets(stories, only_front=not args.all, force=args.force, limit=args.limit)

    if not targets:
        print("All selected stories are already enriched.")
        return 0

    print(f"Selected {len(targets)} story/stories (model={args.model}, api={args.api_base})")
    if args.dry_run:
        for story in targets:
            print(f"DRY   [{story.get('topic')}] {(story.get('title') or '')[:80]}")
        return 0

    updated = 0
    for story in targets:
        title = (story.get("title") or "")[:70]
        source_text = f"{story.get('title') or ''} {story.get('description') or ''}"
        try:
            raw = call_openai_compatible(
                api_base=args.api_base,
                model=args.model,
                api_key=args.api_key,
                user_prompt=build_user_prompt(story),
            )
            parsed = extract_json_object(raw)
            cleaned = validate_enrichment(parsed, source_text)
            if not cleaned["plain"] or not cleaned["why"]:
                raise ValueError("Enrichment missing required plain/why fields")
            story.update(cleaned)
            updated += 1
            print(f"OK    {title} ({len(cleaned['compare'])} figures, {len(cleaned['facts'])} facts)")
        except (urllib.error.URLError, ValueError, KeyError, json.JSONDecodeError, OSError) as exc:
            print(f"FAIL  {title}: {exc}", file=sys.stderr)

    if updated:
        if args.stories == STORIES_PATH:
            save_stories(stories)
        else:
            tmp = args.stories.with_suffix(".json.tmp")
            payload["stories"] = stories
            tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
            tmp.replace(args.stories)
    print(f"Enriched {updated}/{len(targets)} stories.")
    return 0 if updated > 0 else 1


if __name__ == "__main__":
    sys.exit(main())
