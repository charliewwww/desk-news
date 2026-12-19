"""Comprehensive stdlib unittest suite for DESK (rank, refresh, enrich, serve)."""

from __future__ import annotations

import json
import struct
import sys
import tempfile
import unittest
from pathlib import Path

SITE_DIR = Path(__file__).resolve().parent.parent / "site"
if str(SITE_DIR) not in sys.path:
    sys.path.insert(0, str(SITE_DIR))

import enrich  # noqa: E402
import rank  # noqa: E402
import refresh  # noqa: E402
import serve  # noqa: E402


class TestRank(unittest.TestCase):
    def test_focus_place_edge_cases(self):
        self.assertTrue(rank.is_focus_place({"title": "Chip plant opens in Hong Kong", "publisher": "BBC News"}))
        self.assertTrue(rank.is_focus_place({"title": "新加坡推出新規則"}))
        self.assertTrue(rank.is_focus_place({"title": "U.S. regulators fine a bank"}))
        self.assertTrue(rank.is_focus_place({"title": "US stocks rise after the open"}))
        # Currency and ordinary pronoun "us" must NOT trigger United States match
        self.assertFalse(rank.is_focus_place({"title": "The chipmaker added US$1 trillion"}))
        self.assertFalse(rank.is_focus_place({"title": "Researchers tell us about a new battery"}))
        # Publisher name containing "China" must NOT trigger China geo-match
        self.assertFalse(
            rank.is_focus_place(
                {
                    "title": "Markets column",
                    "description": "From the South China Morning Post business desk",
                    "publisher": "South China Morning Post",
                }
            )
        )

    def test_quotas_diversity_and_overflow_borrowing(self):
        stories = [
            {
                "id": f"t{i}",
                "title": f"Tech story {i}",
                "url": f"https://example.com/t{i}",
                "topic": "technology",
                "published": f"2026-12-19T0{i}:00:00Z",
                "publisher": "Example",
            }
            for i in range(6)
        ]
        stories.append(
            {
                "id": "thk",
                "title": "Hong Kong chip design update",
                "url": "https://example.com/thk",
                "topic": "technology",
                "published": "2026-12-18T00:00:00Z",
                "publisher": "Example",
            }
        )
        lead, lead_topic, sections = rank.select_front_page(stories)
        self.assertEqual(lead["id"], "thk")
        self.assertEqual(lead_topic, "technology")
        tech_group = dict((t, g) for t, _l, g in sections)["technology"]
        self.assertEqual(len(tech_group), 4)


class TestRefresh(unittest.TestCase):
    def test_normalize_url_strips_tracking_params(self):
        raw = "HTTPS://Example.COM/news/story/?utm_source=x&b=2&fbclid=abc&a=1#frag"
        self.assertEqual(refresh.normalize_url(raw), "https://example.com/news/story?a=1&b=2")

    def test_larger_image_url_upgrades_bbc_and_query_width(self):
        bbc = "https://ichef.bbci.co.uk/news/480/cpsprodpb/test.jpg"
        self.assertEqual(
            refresh.larger_image_url(bbc),
            "https://ichef.bbci.co.uk/news/2048/cpsprodpb/test.jpg",
        )
        other = "https://cdn.example.com/photo.jpg?w=600&q=80"
        self.assertEqual(refresh.larger_image_url(other), "https://cdn.example.com/photo.jpg?w=2000&q=80")

    def test_binary_image_width_png_and_gif(self):
        with tempfile.TemporaryDirectory() as tmp:
            png_path = Path(tmp) / "test.png"
            # Minimal valid PNG signature + IHDR chunk header with width=1920, height=1080
            png_bytes = b"\x89PNG\r\n\x1a\n" + b"\x00\x00\x00\x0dIHDR" + struct.pack(">II", 1920, 1080) + b"\x00" * 10
            png_path.write_bytes(png_bytes)
            self.assertEqual(refresh.image_width(png_path), 1920)

            gif_path = Path(tmp) / "test.gif"
            gif_bytes = b"GIF89a" + struct.pack("<HH", 1280, 720) + b"\x00" * 10
            gif_path.write_bytes(gif_bytes)
            self.assertEqual(refresh.image_width(gif_path), 1280)

    def test_merge_story_preserves_enriched_fields(self):
        url = "https://example.com/item-1"
        by_url = {
            url: {
                "url": url,
                "topic": "technology",
                "plain": "Plain headline",
                "plain_zh": "中文標題",
                "why": "Matters because X.",
                "why_zh": "原因如此。",
                "compare": [{"value": "42%", "label": "gain"}],
                "facts": ["Fact 1"],
                "facts_zh": ["事實 1"],
                "image_url": "https://cdn.example.com/a.jpg",
                "image": "/images/0123456789abcdef.jpg",
            }
        }
        incoming = {
            "url": url,
            "topic": "technology",
            "title": "Raw RSS title",
            "summary": "",
            "insight": "",
            "facts": [],
            "image_url": "https://cdn.example.com/a.jpg",
            "image": "",
        }
        refresh.merge_story(by_url, incoming)
        merged = by_url[url]
        self.assertEqual(merged["plain"], "Plain headline")
        self.assertEqual(merged["plain_zh"], "中文標題")
        self.assertEqual(merged["why"], "Matters because X.")
        self.assertEqual(merged["compare"], [{"value": "42%", "label": "gain"}])
        self.assertEqual(merged["image"], "/images/0123456789abcdef.jpg")

    def test_prune_unused_images(self):
        with tempfile.TemporaryDirectory() as tmp:
            img_dir = Path(tmp)
            keep_file = img_dir / "aaaaaaaaaaaaaaaa.jpg"
            stale_file = img_dir / "bbbbbbbbbbbbbbbb.webp"
            gitkeep = img_dir / ".gitkeep"
            keep_file.write_bytes(b"x" * 1000)
            stale_file.write_bytes(b"y" * 1000)
            gitkeep.write_text("", encoding="utf-8")

            removed = refresh.prune_unused_images([{"id": "aaaaaaaaaaaaaaaa"}], image_dir=img_dir)
            self.assertEqual(removed, 1)
            self.assertTrue(keep_file.exists())
            self.assertFalse(stale_file.exists())
            self.assertTrue(gitkeep.exists())


class TestEnrich(unittest.TestCase):
    def test_extract_json_object_handles_fences(self):
        raw = '```json\n{"plain": "Clean title", "why": "Reason"}\n```'
        parsed = enrich.extract_json_object(raw)
        self.assertEqual(parsed["plain"], "Clean title")

    def test_validate_enrichment_drops_ungrounded_figures(self):
        source = "Local model hit 42 tok/s on a single GPU and reached 83.4% F1."
        candidate = {
            "plain": "Local model hits 42 tok/s on one GPU",
            "plain_zh": "本地模型於單張 GPU 達 42 tok/s",
            "why": "Fast local inference avoids cloud API fees.",
            "why_zh": "快速本地推理可免除雲端 API 費用。",
            "compare": [
                {"value": "42 tok/s", "label": "single GPU throughput", "value_zh": "42 tok/s", "label_zh": "單卡吞吐"},
                {"value": "99%", "label": "hallucinated metric", "value_zh": "99%", "label_zh": "虛構指標"},
                {"value": "No figure", "label": "placeholder"},
            ],
            "facts": ["Runs on one GPU.", "Achieved 83.4% F1."],
            "facts_zh": ["於單張 GPU 運行。", "達 83.4% F1。"],
        }
        cleaned = enrich.validate_enrichment(candidate, source)
        self.assertEqual(len(cleaned["compare"]), 1)
        self.assertEqual(cleaned["compare"][0]["value"], "42 tok/s")
        self.assertEqual(len(cleaned["facts"]), 2)


class TestServe(unittest.TestCase):
    def test_safe_http_url_blocks_javascript(self):
        self.assertEqual(serve.safe_http_url("https://example.com/a"), "https://example.com/a")
        self.assertEqual(serve.safe_http_url("http://example.com/a"), "http://example.com/a")
        self.assertEqual(serve.safe_http_url("javascript:alert(1)"), "")
        self.assertEqual(serve.safe_http_url("data:text/html,hi"), "")

    def test_render_front_and_story_escape_xss(self):
        payload = {
            "updated": "2026-12-19T08:00:00Z",
            "stories": [
                {
                    "id": "0123456789abcdef",
                    "url": "javascript:alert(1)",
                    "title": '<script>alert("x")</script>',
                    "plain": 'Safe <img src=x onerror=1>',
                    "plain_zh": "測試標題",
                    "why": "Matters now.",
                    "why_zh": "重點原因。",
                    "publisher": "News<Desk>",
                    "topic": "technology",
                    "published": "2026-12-19T07:00:00Z",
                }
            ],
        }
        front_html = serve.render_front(payload)
        self.assertNotIn("<script>alert", front_html)
        self.assertNotIn("<img src=x", front_html)
        self.assertIn("測試標題", front_html)

        story_html = serve.render_story(payload["stories"][0])
        self.assertNotIn("javascript:alert", story_html)

    def test_export_static_builds_standalone_site(self):
        example_path = SITE_DIR / "data" / "stories.example.json"
        with tempfile.TemporaryDirectory() as tmp:
            out = serve.export_static(Path(tmp) / "dist", stories_path=example_path)
            self.assertTrue((out / "index.html").is_file())
            self.assertTrue((out / "assets" / "site.css").is_file())
            self.assertTrue((out / "story" / "demo000000000001" / "index.html").is_file())
            html = (out / "index.html").read_text(encoding="utf-8")
            self.assertIn('href="./assets/site.css"', html)
            self.assertIn('href="story/demo000000000001/index.html"', html)


if __name__ == "__main__":
    unittest.main()
