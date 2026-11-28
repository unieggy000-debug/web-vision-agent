"""Offline page-height, lazy-load, segment and blank-coverage regression."""

import json
import tempfile
import unittest
from pathlib import Path

from playwright.sync_api import sync_playwright

from agent.prompts import _compact_result
from tools.vision import _prepare_visual_input
from tools.screenshot import (
    _blank_bands, _capture_mismatch_bands, _capture_with_coverage, _coverage_status,
)


LAZY_PAGE = """<!doctype html><html><head><style>
body { margin: 0; background: white; font: bold 48px sans-serif; }
section { height: 900px; display: flex; align-items: center; justify-content: center; }
section.lazy { visibility: hidden; }
section.lazy.ready { visibility: visible; }
</style></head><body>
<section>First visible section</section>
<section class="lazy">Second loaded on scroll</section>
<section class="lazy">Third loaded on scroll</section>
<script>function reveal() {
  document.querySelectorAll('section.lazy').forEach(el => {
    const r = el.getBoundingClientRect();
    if (r.top < innerHeight && r.bottom > 0) el.classList.add('ready');
  });
}
addEventListener('scroll', reveal); reveal();</script>
</body></html>"""

DYNAMIC_PAGE = """<!doctype html><html><head><style>
body { margin: 0; font: bold 42px sans-serif; }
section { height: 900px; display: flex; align-items: center; justify-content: center; }
</style></head><body>
<section>Top section</section><section>First bottom</section>
<script>let grown = false;
addEventListener('scroll', () => {
  if (!grown && scrollY >= 850) {
    grown = true;
    for (let i = 0; i < 3; i++) {
      const s = document.createElement('section');
      s.textContent = 'Dynamically appended section ' + i;
      document.body.appendChild(s);
    }
  }
});</script></body></html>"""


class ScreenshotCoverageTests(unittest.TestCase):
    def test_lazy_sections_are_triggered_and_segmented(self):
        with tempfile.TemporaryDirectory() as directory, sync_playwright() as playwright:
            browser = playwright.chromium.launch(headless=True)
            try:
                page = browser.new_page(viewport={"width": 900, "height": 900})
                page.set_content(LAZY_PAGE, wait_until="domcontentloaded")
                path = Path(directory) / "fixture.png"
                coverage = _capture_with_coverage(page, path, "screenshots/fixture.png")
                metadata = json.loads(path.with_suffix(".coverage.json").read_text(encoding="utf-8"))
                self.assertTrue(path.is_file())
                self.assertGreaterEqual(coverage["segment_count"], 3)
                self.assertEqual(metadata["document_height_before"], 2700)
                self.assertGreater(metadata["segments"][-1]["visible_text_chars"], 10)
                self.assertEqual(coverage["status"], "segments_complete")
                self.assertEqual(metadata["unscanned_intervals"], [])
                self.assertEqual(metadata["valid_segment_count"], metadata["segment_count"])
                compact = _compact_result("screenshot", {
                    "ok": True, "screenshot_path": "screenshots/fixture.png", "coverage": coverage,
                })
                self.assertEqual(compact["coverage"]["status"], "segments_complete")
                for segment in metadata["segments"]:
                    name = Path(segment["screenshot_path"]).name
                    self.assertTrue((Path(directory) / name).is_file())
                    self.assertEqual(segment["content_status"], "complete")
            finally:
                browser.close()

    def test_dynamic_height_reaches_new_bottom_and_segment_is_vision_ready(self):
        with tempfile.TemporaryDirectory() as directory, sync_playwright() as playwright:
            browser = playwright.chromium.launch(headless=True)
            try:
                page = browser.new_page(viewport={"width": 900, "height": 900})
                page.set_content(DYNAMIC_PAGE, wait_until="domcontentloaded")
                path = Path(directory) / "growing.png"
                coverage = _capture_with_coverage(page, path, "screenshots/growing.png")
                metadata = json.loads(path.with_suffix(".coverage.json").read_text(encoding="utf-8"))
                self.assertEqual(metadata["document_height_before"], 1800)
                self.assertEqual(metadata["final_page_height"], 4500)
                self.assertEqual(metadata["unscanned_intervals"], [])
                self.assertGreater(metadata["valid_segment_count"], 0)
                coordinates = [(s["actual_y"], s["document_height_at_capture"]) for s in metadata["segments"]]
                self.assertEqual(len(coordinates), len(set(coordinates)))
                self.assertTrue(all(
                    s["content_ink_ratio"] >= 0.006 or s["content_reason"] in {"text", "media"}
                    for s in metadata["segments"] if s["content_status"] == "complete"
                ))
                self.assertEqual(metadata["visual_input_scope"], "individual_segments_not_stitched")
                self.assertTrue(coverage["preferred_visual_input_path"].endswith("_segment_00.png"))
                self.assertNotEqual(coverage["preferred_visual_input_path"], "screenshots/growing.png")
                for image_path in metadata["visual_input_paths"]:
                    local = Path(directory) / Path(image_path).name
                    payload, pre = _prepare_visual_input(local)
                    self.assertTrue(payload.startswith("data:image/"))
                    self.assertEqual(pre["visual_coverage_status"], "full_image_submitted")
            finally:
                browser.close()

    def test_blank_regions_cannot_be_reported_as_complete(self):
        segments = [
            {"ink_ratio": 0.0, "visible_text_chars": 0, "visible_media": 0},
            {"ink_ratio": 0.0, "visible_text_chars": 0, "visible_media": 0},
        ]
        self.assertEqual(_coverage_status(segments, [1, 2], 2700, 2700, 1800, 900),
                         "partial_full_page_blank_regions")
        self.assertEqual(_coverage_status(segments, [], 2700, 2700, 1800, 900),
                         "partial_blank_segments")
        self.assertEqual(_coverage_status(segments, [], 2700, 4000, 1800, 900),
                         "partial_height_not_scanned")

    def test_previous_vercel_evidence_has_blank_bands(self):
        baseline = Path(__file__).resolve().parent.parent / "screenshots" / (
            "screenshot_20261109_163113_771994_ca9b477c_a5e086c1.png"
        )
        if not baseline.is_file():
            self.skipTest("Prior V02-002 screenshot is not present in this checkout")
        self.assertGreaterEqual(len(_blank_bands(baseline, 900)), 2)

    def test_viewport_content_missing_from_full_page_is_flagged(self):
        segments = [
            {"actual_y": 1800, "ink_ratio": 0.04, "visible_text_chars": 120, "visible_media": 0},
            {"actual_y": 2700, "ink_ratio": 0.0, "visible_text_chars": 0, "visible_media": 0},
        ]
        self.assertEqual(_capture_mismatch_bands(segments, [0, 2, 3], 900), [2])


if __name__ == "__main__":
    unittest.main()
