"""Comprehensive stdlib unittest suite for DESK (rank, refresh, enrich, serve)."""

from __future__ import annotations

from datetime import datetime, timezone
import json
import struct
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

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
        titles = [
            "Quantum processor cools below millikelvin barrier",
            "Lithium battery cathode doubles grid lifespan",
            "Optical fiber cable expands transpacific capacity",
            "Rust compiler backend cuts build latency sharply",
            "Orbital rocket telemetry adds autonomous abort",
            "Dexterous robot gripper handles fragile glassware",
        ]
        stories = [
            {
                "id": f"t{i}",
                "title": titles[i],
                "url": f"https://example.com/t{i}",
                "topic": "technology",
                "published": f"2026-12-19T0{i}:00:00Z",
                "publisher": f"Outlet{i}",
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
                "publisher": "SCMP",
            }
        )
        lead, lead_topic, sections = rank.select_front_page(stories)
        self.assertEqual(lead["id"], "thk")
        self.assertEqual(lead_topic, "technology")
        tech_group = dict((t, g) for t, _l, g in sections)["technology"]
        self.assertEqual(len(tech_group), 4)

    def test_time_decay_ages_out_stale_regional_stories(self):
        now = datetime(2026, 12, 23, 12, 0, tzinfo=timezone.utc)
        fresh_global = {
            "id": "fresh-eu",
            "title": "European fusion reactor hits new plasma record",
            "url": "https://example.com/eu",
            "topic": "science",
            "published": "2026-12-23T11:00:00Z",
            "publisher": "Nature",
        }
        recent_hk = {
            "id": "recent-hk",
            "title": "Hong Kong university unveils compact photonic chip",
            "url": "https://example.com/hk",
            "topic": "science",
            "published": "2026-12-22T20:00:00Z",
            "publisher": "SCMP",
        }
        stale_china = {
            "id": "stale-cn",
            "title": "China battery factory opens expansion phase",
            "url": "https://example.com/cn",
            "topic": "science",
            "published": "2026-12-16T08:00:00Z",
            "publisher": "BBC",
        }
        self.assertGreater(rank.story_score(recent_hk, now=now), rank.story_score(fresh_global, now=now))
        self.assertGreater(rank.story_score(fresh_global, now=now), rank.story_score(stale_china, now=now))

    def test_cross_publisher_story_clustering(self):
        stories = [
            {
                "id": "s1",
                "title": "NVIDIA unveils Blackwell Ultra AI chips for data centers",
                "plain": "NVIDIA unveils Blackwell Ultra AI chips",
                "why": "Sets the new training speed bar.",
                "image": "/images/s1.jpg",
                "url": "https://verge.example/nvda",
                "topic": "technology",
                "published": "2026-12-23T09:00:00Z",
                "publisher": "The Verge",
            },
            {
                "id": "s2",
                "title": "NVIDIA unveils Blackwell Ultra AI chips for cloud data centers",
                "url": "https://ars.example/nvda",
                "topic": "technology",
                "published": "2026-12-23T08:30:00Z",
                "publisher": "Ars Technica",
            },
            {
                "id": "s3",
                "title": "NVIDIA unveils Blackwell Ultra AI chips for data centers",
                "url": "https://bbc.example/nvda",
                "topic": "technology",
                "published": "2026-12-20T01:00:00Z",  # > 36h apart — stays separate
                "publisher": "BBC News",
            },
        ]
        clustered = rank.cluster_stories(stories)
        self.assertEqual(len(clustered), 2)
        primary = next(s for s in clustered if s["id"] == "s1")
        self.assertEqual([a["publisher"] for a in primary["also_covered"]], ["Ars Technica"])

        # Plural normalization ("storms" == "storm") clusters real-world storm coverage
        storms = [
            {
                "id": "w1",
                "title": "Winter storms disrupt Christmas travel across the United States",
                "url": "https://npr.example/storm",
                "topic": "other",
                "published": "2026-12-23T08:00:00Z",
                "publisher": "NPR",
            },
            {
                "id": "w2",
                "title": "A severe US storm is set to disrupt holiday travel",
                "url": "https://bbc.example/storm",
                "topic": "other",
                "published": "2026-12-23T07:00:00Z",
                "publisher": "BBC News",
            },
        ]
        self.assertEqual(len(rank.cluster_stories(storms)), 1)

    def test_soft_publisher_diversity_cap(self):
        stories = [
            {
                "id": f"bbc-{i}",
                "title": f"Distinct UK retail policy shift {i} in London",
                "url": f"https://bbc.example/{i}",
                "topic": "business",
                "published": f"2026-12-23T1{i}:00:00Z",
                "publisher": "BBC Business",
            }
            for i in range(4)
        ] + [
            {
                "id": "cna-1",
                "title": "Singapore port throughput climbs on semiconductor exports",
                "url": "https://cna.example/1",
                "topic": "business",
                "published": "2026-12-23T09:00:00Z",
                "publisher": "Channel NewsAsia",
            }
        ]
        _lead, _topic, sections = rank.select_front_page(stories)
        all_picked = rank.flat_front_page(stories)
        bbc_count = sum(1 for s in all_picked if s["publisher"] == "BBC Business")
        cna_count = sum(1 for s in all_picked if s["publisher"] == "Channel NewsAsia")
        self.assertGreaterEqual(cna_count, 1)
        self.assertLessEqual(bbc_count, 2)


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
    def test_extract_json_object_handles_fences_and_think_tags(self):
        raw = '<think>Let me analyze the numbers carefully...</think>\n```json\n{"plain": "Clean title", "why": "Reason"}\n```'
        parsed = enrich.extract_json_object(raw)
        self.assertEqual(parsed["plain"], "Clean title")
        self.assertEqual(parsed["why"], "Reason")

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

    def test_simplified_chinese_detection_and_auto_retry(self):
        self.assertEqual(enrich.detect_simplified_chars("香港推出新人工智能計劃"), [])
        leaked = enrich.detect_simplified_chars("中国企业发布新计划")
        self.assertIn("国", leaked)
        self.assertIn("发", leaked)

        story = {
            "id": "s-zh",
            "title": "Hong Kong launches 20% R&D subsidy for chip startups",
            "description": "The subsidy covers 20% of lab costs.",
            "publisher": "SCMP",
            "topic": "technology",
        }
        first_resp = json.dumps(
            {
                "plain": "Hong Kong adds 20% R&D subsidy for chip startups",
                "plain_zh": "香港为芯片初创企业提供20%研发补贴",
                "why": "Lower lab costs speed up local hardware testing.",
                "why_zh": "降低实验室成本可加快本地硬件测试。",
                "compare": [{"value": "20%", "label": "lab cost subsidy", "value_zh": "20%", "label_zh": "实验室补贴"}],
                "facts": ["Subsidy covers 20% of lab costs."],
                "facts_zh": ["补贴涵盖20%实验室费用。"],
            }
        )
        second_resp = json.dumps(
            {
                "plain": "Hong Kong adds 20% R&D subsidy for chip startups",
                "plain_zh": "香港為晶片初創提供 20% 研發補貼",
                "why": "Lower lab costs speed up local hardware testing.",
                "why_zh": "降低實驗室成本可加快本地硬件測試。",
                "compare": [{"value": "20%", "label": "lab cost subsidy", "value_zh": "20%", "label_zh": "實驗室補貼"}],
                "facts": ["Subsidy covers 20% of lab costs."],
                "facts_zh": ["補貼涵蓋 20% 實驗室費用。"],
            }
        )
        with mock.patch.object(enrich, "call_openai_compatible", side_effect=[first_resp, second_resp]) as mocked:
            cleaned, grade = enrich.enrich_single_story(
                story,
                api_base="http://127.0.0.1:11434/v1",
                model="qwen3.5:9b",
                api_key="",
            )
            self.assertEqual(mocked.call_count, 2)
            self.assertTrue(grade["zh_pure"])
            self.assertEqual(grade["score"], 1.0)
            self.assertEqual(cleaned["plain_zh"], "香港為晶片初創提供 20% 研發補貼")


class TestServe(unittest.TestCase):
    def test_safe_http_url_blocks_javascript(self):
        self.assertEqual(serve.safe_http_url("https://example.com/a"), "https://example.com/a")
        self.assertEqual(serve.safe_http_url("http://example.com/a"), "http://example.com/a")
        self.assertEqual(serve.safe_http_url("javascript:alert(1)"), "")
        self.assertEqual(serve.safe_http_url("data:text/html,hi"), "")

    def test_watchlist_matching_and_story_links(self):
        wl = {
            "marketpulse_url": "http://localhost:3000",
            "tickers": {
                "NVDA": ["nvidia", "nvda"],
                "0700.HK": ["tencent", "騰訊"],
            },
        }
        tech_story = {
            "id": "st1",
            "topic": "technology",
            "title": "Tencent partners with NVIDIA on cloud inference",
            "url": "https://example.com/t",
            "publisher": "SCMP",
            "published": "2026-12-23T08:00:00Z",
        }
        sports_story = {
            "id": "sp1",
            "topic": "sports",
            "title": "Tencent esports tournament finals in Hong Kong",
            "url": "https://example.com/s",
            "publisher": "SCMP",
            "published": "2026-12-23T08:00:00Z",
        }
        self.assertEqual(serve.match_watchlist_tickers(tech_story, wl), ["NVDA", "0700.HK"])
        self.assertEqual(serve.match_watchlist_tickers(sports_story, wl), [])

        story_html = serve.render_story(tech_story, watchlist=wl)
        self.assertIn("http://localhost:3000/tickers?ticker=0700.HK", story_html)
        self.assertIn("http://localhost:3000/tickers?ticker=NVDA", story_html)

    def test_render_front_and_story_escape_xss_and_render_cluster_and_tools(self):
        payload = {
            "updated": "2026-12-23T08:00:00Z",
            "stories": [
                {
                    "id": "0123456789abcdef",
                    "url": "javascript:alert(1)",
                    "title": '<script>alert("x")</script>',
                    "plain": "Safe <img src=x onerror=1>",
                    "plain_zh": "測試標題",
                    "why": "Matters now.",
                    "why_zh": "重點原因。",
                    "publisher": "News<Desk>",
                    "topic": "technology",
                    "published": "2026-12-23T07:00:00Z",
                },
                {
                    "id": "fedcba9876543210",
                    "url": "https://bbc.example/story",
                    "title": "Safe <img src=x onerror=1> follow up",
                    "plain": "Safe <img src=x onerror=1>",
                    "publisher": "BBC News",
                    "topic": "technology",
                    "published": "2026-12-23T06:30:00Z",
                },
            ],
        }
        live_html = serve.render_front(payload, enable_live_refresh=True, watchlist={})
        self.assertNotIn("<script>alert", live_html)
        self.assertNotIn("<img src=x", live_html)
        self.assertIn("測試標題", live_html)
        self.assertIn('id="listen-btn"', live_html)
        self.assertIn('id="saved-filter-btn"', live_html)
        self.assertIn('id="refresh-btn"', live_html)
        self.assertIn("Also covered by: BBC News", live_html)

        static_html = serve.render_front(payload, enable_live_refresh=False, watchlist={})
        self.assertNotIn('id="refresh-btn"', static_html)

        clustered_lead = rank.flat_front_page(payload["stories"])[0]
        story_html = serve.render_story(clustered_lead, watchlist={})
        self.assertNotIn("javascript:alert", story_html)
        self.assertIn("https://bbc.example/story", story_html)

    def test_export_static_builds_standalone_site_and_archive(self):
        example_path = SITE_DIR / "data" / "stories.example.json"
        with tempfile.TemporaryDirectory() as tmp:
            out = serve.export_static(Path(tmp) / "dist", stories_path=example_path, archive=True)
            self.assertTrue((out / "index.html").is_file())
            self.assertTrue((out / "assets" / "site.css").is_file())
            self.assertTrue((out / "story" / "demo000000000001" / "index.html").is_file())
            html = (out / "index.html").read_text(encoding="utf-8")
            self.assertIn('href="./assets/site.css"', html)
            self.assertIn('href="story/demo000000000001/index.html"', html)
            self.assertNotIn('id="refresh-btn"', html)
            # Archive snapshot exists and rewrites story links cleanly
            archive_files = list((out / "archive").glob("*/index.html"))
            self.assertEqual(len(archive_files), 1)
            arch_html = archive_files[0].read_text(encoding="utf-8")
            self.assertIn('href="../../assets/site.css"', arch_html)
            self.assertIn('href="../../story/demo000000000001/index.html"', arch_html)


if __name__ == "__main__":
    unittest.main()
