"""Offline screenshot→vision→case handoff tests; model and database are mocked."""

import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

from PIL import Image, ImageDraw

from tools import vision, visual_handoff
from tools import memory
from tools.memory import _attach_local_visual_evidence, _normalize_case


class MultiSegmentVisualTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        (self.root / "screenshots").mkdir()
        root_patch = patch.multiple(vision, PROJECT_ROOT=self.root)
        handoff_patch = patch.multiple(visual_handoff, PROJECT_ROOT=self.root)
        root_patch.start()
        handoff_patch.start()
        self.addCleanup(root_patch.stop)
        self.addCleanup(handoff_patch.stop)

    def capture(self, count=13, attributed=True):
        segments = []
        for i in range(count):
            filename = f"site_segment_{i:02d}.png"
            path = self.root / "screenshots" / filename
            image = Image.new("RGB", (120, 80), "white")
            ImageDraw.Draw(image).text((5, 5), f"Section {i}", fill="black")
            image.save(path)
            segments.append({"segment_id": f"segment_{i:02d}",
                             "screenshot_path": f"screenshots/{filename}",
                             "scanned_interval": [i * 100, (i + 1) * 100],
                             "content_status": "complete"})
        metadata = {"status": "segments_complete", "final_page_height": count * 100,
                    "valid_segment_count": count, "segments": segments,
                    "unscanned_intervals": [],
                    "visual_input_scope": "individual_segments_not_stitched"}
        (self.root / "screenshots/site.coverage.json").write_text(json.dumps(metadata), encoding="utf-8")
        observations = [{"segment_id": f"segment_{i:02d}", "observation": f"Observed section {i}"}
                        for i in (0, count // 2, count - 1)] if attributed else []
        response = MagicMock()
        response.choices[0].message.content = json.dumps({"style": "Editorial", "layout": "Hero and sections",
                                                         "segment_observations": observations})
        return segments, response

    def test_thirteen_segments_submit_top_middle_bottom_and_persist_partial_scope(self):
        segments, response = self.capture()
        client = MagicMock()
        client.chat.completions.create.return_value = response
        original = (self.root / "screenshots/site_segment_00.png").read_bytes()
        with patch.object(vision, "_api_key", return_value="mock-only"), patch.object(vision, "OpenAI", return_value=client):
            result = vision.analyze_visual(segments[0]["screenshot_path"])
        self.assertTrue(result["ok"], result.get("error"))
        request = client.chat.completions.create.call_args.kwargs
        self.assertEqual(len([x for x in request["messages"][1]["content"] if x["type"] == "image_url"]), 3)
        self.assertEqual(request["max_tokens"], vision.MAX_VISUAL_OUTPUT_TOKENS)
        evidence = result["visual_evidence"]
        self.assertEqual([x["segment_id"] for x in evidence["analyzed_segments"]],
                         ["segment_00", "segment_06", "segment_12"])
        self.assertEqual(evidence["analyzed_intervals"], [[0, 100], [600, 700], [1200, 1300]])
        self.assertEqual(evidence["unanalyzed_intervals"], [[100, 600], [700, 1200]])
        self.assertFalse(evidence["full_page_visual_analysis"])
        self.assertEqual((self.root / "screenshots/site_segment_00.png").read_bytes(), original)
        case = {"url": "https://example.org", "screenshots": [segments[0]["screenshot_path"]],
                "visual": result["analysis"]}
        enriched = _attach_local_visual_evidence(case)
        normalized = _normalize_case(enriched, "case_mock", "https://example.org")
        self.assertEqual(len(normalized["screenshots"]), 3)
        self.assertFalse(normalized["visual"]["analysis_coverage"]["full_page_visual_analysis"])
        self.assertEqual(normalized["visual"]["segment_observations"][-1]["segment_id"], "segment_12")
        db = MagicMock()
        db.table.return_value.select.return_value.eq.return_value.limit.return_value.execute.return_value.data = []
        with patch.object(memory, "_find_by_url", return_value=None), patch.object(memory, "get_supabase", return_value=db), patch.object(memory, "update_case_embedding", return_value={"ok": True}):
            save_result = memory.save_case(case=case)
        self.assertTrue(save_result["saved"], save_result.get("error"))
        inserted = db.table.return_value.insert.call_args.args[0]
        self.assertEqual(len(inserted["screenshots"]), 3)
        self.assertEqual(inserted["visual"]["analysis_coverage"]["analysis_status"], "partial_or_unverified")
        self.assertEqual(save_result["visual_analysis_status"], "partial_or_unverified")

    def test_missing_per_image_attribution_cannot_claim_full_page(self):
        segments, response = self.capture(count=2, attributed=False)
        client = MagicMock()
        client.chat.completions.create.return_value = response
        with patch.object(vision, "_api_key", return_value="mock-only"), patch.object(vision, "OpenAI", return_value=client):
            result = vision.analyze_visual(segments[0]["screenshot_path"])
        self.assertTrue(result["ok"])
        self.assertFalse(result["visual_evidence"]["full_page_visual_analysis"])
        self.assertFalse(result["visual_evidence"]["attributed_segment_observations"])

    def test_all_two_segments_with_attribution_can_claim_complete(self):
        segments, response = self.capture(count=2)
        client = MagicMock()
        client.chat.completions.create.return_value = response
        with patch.object(vision, "_api_key", return_value="mock-only"), patch.object(vision, "OpenAI", return_value=client):
            result = vision.analyze_visual(segments[0]["screenshot_path"])
        self.assertTrue(result["visual_evidence"]["full_page_visual_analysis"])
        self.assertEqual(result["visual_evidence"]["unanalyzed_intervals"], [])

    def test_no_manifest_keeps_single_image_compatibility(self):
        image = self.root / "screenshots/standalone.png"
        Image.new("RGB", (20, 20), "white").save(image)
        client = MagicMock()
        client.chat.completions.create.return_value.choices[0].message.content = '{"style":"simple"}'
        with patch.object(vision, "_api_key", return_value="mock-only"), patch.object(vision, "OpenAI", return_value=client):
            result = vision.analyze_visual("screenshots/standalone.png")
        self.assertTrue(result["ok"])
        self.assertEqual(result["input_preprocessing"]["images_submitted"], 1)
        self.assertFalse(result["visual_evidence"]["full_page_visual_analysis"])
        self.assertIsNone(visual_handoff.read_visual_artifact("screenshots/standalone.png"))


if __name__ == "__main__":
    unittest.main()
