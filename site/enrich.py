"""Zero-dependency local LLM editorial enricher for DESK.

Reads site/data/stories.json, selects unenriched front-page stories (or all
matching stories), calls any local Ollama / vLLM / OpenAI-compatible endpoint
concurrently using Python's standard library only, strips `<think>...</think>`
reasoning blocks, validates grounded figures against source text, checks Hong
Kong Traditional Chinese purity (with 1 automatic correction retry if
Simplified Chinese leaks), and writes bilingual fields atomically.

Also includes a zero-dependency `--eval` scoring harness (`score_enrichment`)
to benchmark local models on schema completeness, figure grounding, conciseness,
and Traditional Chinese purity.
"""

from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor, as_completed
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
DEFAULT_WORKERS = 3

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
_THINK_BLOCK_RE = re.compile(r"<think>.*?</think>", flags=re.I | re.S)
_UNCLOSED_THINK_RE = re.compile(r"<think>.*$", flags=re.I | re.S)

# High-signal Simplified-only characters that should never appear in Hong Kong
# Traditional Chinese editorial copy.
_SIMPLIFIED_ONLY_CHARS = frozenset(
    "国发体为这们个过时会开关经济产业际东车机电"
    "脑网络讯资银币亿实现导术项应报场长门问间动务"
    "员议论证识计设许语调谈质贸费赛输运进远选还达适"
    "医铁错钱险陆难离虽领题额馆马验龙"
)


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


def strip_reasoning_tags(raw_text: str) -> str:
    """Remove `<think>...</think>` blocks emitted by reasoning models (e.g. qwen3.5)."""
    text = raw_text or ""
    text = _THINK_BLOCK_RE.sub("", text)
    text = _UNCLOSED_THINK_RE.sub("", text)
    return text.strip()


def detect_simplified_chars(text: str) -> list[str]:
    """Return sorted unique Simplified-only characters leaked into Traditional Chinese text."""
    if not text:
        return []
    found = {ch for ch in text if ch in _SIMPLIFIED_ONLY_CHARS}
    return sorted(found)


def detect_simplified_in_enrichment(cleaned: dict) -> list[str]:
    """Check all Traditional Chinese enrichment fields for leaked Simplified characters."""
    chunks = [
        cleaned.get("plain_zh") or "",
        cleaned.get("why_zh") or "",
        *(cleaned.get("facts_zh") or []),
    ]
    for row in cleaned.get("compare") or []:
        if isinstance(row, dict):
            chunks.append(row.get("value_zh") or "")
            chunks.append(row.get("label_zh") or "")
    return detect_simplified_chars(" ".join(chunks))


def extract_json_object(raw_text: str) -> dict:
    """Parse a JSON object from raw model output, tolerating `<think>` tags and code fences."""
    text = strip_reasoning_tags(raw_text)
    if text.startswith("```"):
        text = re.sub(r"^```(?:json)?\s*", "", text, flags=re.I)
        text = re.sub(r"\s*```$", "", text)
    start = text.find("{")
    end = text.rfind("}")
    if start == -1 or end == -1 or end <= start:
        raise ValueError("No JSON object found in LLM response")
    snippet = text[start : end + 1]
    try:
        parsed = json.loads(snippet)
    except json.JSONDecodeError:
        parsed = json.loads(snippet, strict=False)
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


def score_enrichment(cleaned: dict, source_text: str) -> dict:
    """Grade one enrichment output on schema, grounding, conciseness, and HK Traditional purity."""
    source_nums = _extract_numbers(source_text)
    schema_fields = ("plain", "plain_zh", "why", "why_zh")
    schema_present = sum(1 for k in schema_fields if (cleaned.get(k) or "").strip())
    schema_score = schema_present / len(schema_fields)

    compare = cleaned.get("compare") or []
    grounded_ok = 0
    for row in compare:
        nums = _extract_numbers(str(row.get("value") or ""))
        if nums and nums.issubset(source_nums):
            grounded_ok += 1
    grounding_score = 1.0 if not compare else grounded_ok / len(compare)

    why_words = len((cleaned.get("why") or "").split())
    concise_ok = 1 <= why_words <= 32
    leaked_simplified = detect_simplified_in_enrichment(cleaned)
    zh_pure = len(leaked_simplified) == 0

    composite = round(
        0.35 * schema_score
        + 0.30 * grounding_score
        + 0.15 * (1.0 if concise_ok else 0.5)
        + 0.20 * (1.0 if zh_pure else 0.0),
        3,
    )
    return {
        "score": composite,
        "schema_score": round(schema_score, 3),
        "grounding_score": round(grounding_score, 3),
        "why_words": why_words,
        "concise_ok": concise_ok,
        "zh_pure": zh_pure,
        "leaked_simplified": leaked_simplified,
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


def enrich_single_story(
    story: dict,
    *,
    api_base: str,
    model: str,
    api_key: str,
    retry_simplified: bool = True,
) -> tuple[dict, dict]:
    """Call LLM, validate grounded figures, and auto-retry once if Simplified Chinese leaks."""
    source_text = f"{story.get('title') or ''} {story.get('description') or ''}"
    prompt = build_user_prompt(story)
    raw = call_openai_compatible(
        api_base=api_base,
        model=model,
        api_key=api_key,
        user_prompt=prompt,
    )
    parsed = extract_json_object(raw)
    cleaned = validate_enrichment(parsed, source_text)

    leaked = detect_simplified_in_enrichment(cleaned)
    if retry_simplified and leaked:
        nudge = (
            f"{prompt}\n\n"
            f"IMPORTANT CORRECTION: Your previous Traditional Chinese output contained Simplified "
            f"characters ({', '.join(leaked[:8])}). Rewrite using pure Hong Kong Traditional "
            f"Chinese (繁體中文) only."
        )
        try:
            retry_raw = call_openai_compatible(
                api_base=api_base,
                model=model,
                api_key=api_key,
                user_prompt=nudge,
            )
            retry_cleaned = validate_enrichment(extract_json_object(retry_raw), source_text)
            if retry_cleaned["plain"] and retry_cleaned["why"]:
                if len(detect_simplified_in_enrichment(retry_cleaned)) < len(leaked):
                    cleaned = retry_cleaned
        except (urllib.error.URLError, ValueError, KeyError, json.JSONDecodeError, OSError):
            pass

    if not cleaned["plain"] or not cleaned["why"]:
        raise ValueError("Enrichment missing required plain/why fields")
    return cleaned, score_enrichment(cleaned, source_text)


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
        "--workers",
        type=int,
        default=DEFAULT_WORKERS,
        help=f"Concurrent LLM workers (default: {DEFAULT_WORKERS})",
    )
    parser.add_argument(
        "--all",
        action="store_true",
        help="Enrich all unenriched stories instead of only front-page stories",
    )
    parser.add_argument("--force", action="store_true", help="Re-enrich stories even if already populated")
    parser.add_argument("--limit", type=int, default=15, help="Max stories to process per run (default: 15)")
    parser.add_argument("--dry-run", action="store_true", help="Show target stories without calling the model")
    parser.add_argument(
        "--eval",
        action="store_true",
        help="Score already-enriched stories on schema, figure grounding, conciseness, and HK Traditional purity",
    )
    args = parser.parse_args(argv)

    payload = load_json(args.stories, {"stories": []})
    stories = payload.get("stories") or []

    if args.eval:
        pool = flat_front_page(stories) if not args.all else stories
        if args.limit > 0:
            pool = pool[: args.limit]
        reports = [
            (s, score_enrichment(s, f"{s.get('title') or ''} {s.get('description') or ''}"))
            for s in pool
        ]
        if not reports:
            print("No stories to evaluate.")
            return 0
        avg = sum(r["score"] for _, r in reports) / len(reports)
        pure = sum(1 for _, r in reports if r["zh_pure"])
        grounded = sum(1 for _, r in reports if r["grounding_score"] == 1.0)
        print(
            f"DESK Eval ({len(reports)} stories): avg={avg:.3f} | "
            f"grounded={grounded}/{len(reports)} | zh_pure={pure}/{len(reports)}"
        )
        for story, rep in reports:
            flag = "" if rep["zh_pure"] else f" [simplified: {''.join(rep['leaked_simplified'])}]"
            print(f"  {rep['score']:.2f}  {(story.get('plain') or story.get('title') or '')[:68]}{flag}")
        return 0

    targets = select_targets(stories, only_front=not args.all, force=args.force, limit=args.limit)

    if not targets:
        print("All selected stories are already enriched.")
        return 0

    workers = max(1, min(args.workers, len(targets)))
    print(f"Selected {len(targets)} story/stories (model={args.model}, workers={workers}, api={args.api_base})")
    if args.dry_run:
        for story in targets:
            print(f"DRY   [{story.get('topic')}] {(story.get('title') or '')[:80]}")
        return 0

    # Map back onto original `stories` objects by id so atomic write preserves full archive.
    by_id = {s.get("id"): s for s in stories if s.get("id")}
    updated = 0
    results: dict[int, tuple[dict, dict]] = {}

    def _run(idx: int, item: dict):
        return idx, enrich_single_story(
            item,
            api_base=args.api_base,
            model=args.model,
            api_key=args.api_key,
        )

    with ThreadPoolExecutor(max_workers=workers) as pool:
        future_map = {pool.submit(_run, idx, item): (idx, item) for idx, item in enumerate(targets)}
        for future in as_completed(future_map):
            idx, item = future_map[future]
            title = (item.get("title") or "")[:70]
            try:
                _, (cleaned, grade) = future.result()
                results[idx] = (cleaned, grade)
            except (urllib.error.URLError, ValueError, KeyError, json.JSONDecodeError, OSError) as exc:
                print(f"FAIL  {title}: {exc}", file=sys.stderr)

    for idx, item in enumerate(targets):
        if idx not in results:
            continue
        cleaned, grade = results[idx]
        target_obj = by_id.get(item.get("id")) if item.get("id") else item
        if target_obj is not None:
            target_obj.update(cleaned)
        updated += 1
        title = (item.get("title") or "")[:64]
        zh_tag = "zh:ok" if grade["zh_pure"] else f"zh:warn({''.join(grade['leaked_simplified'])})"
        print(
            f"OK    {title} ({len(cleaned['compare'])} figures, {len(cleaned['facts'])} facts, "
            f"score={grade['score']:.2f}, {zh_tag})"
        )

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
