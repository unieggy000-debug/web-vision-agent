"""Offline evidence-grounded visual asset persistence tests."""

import unittest
from unittest.mock import patch

from agent.loop import _run_tool
from agent.state import AgentState
from tools.research_asset import ground_case_in_history


def sample_history():
    return [
        {"step": 1, "tool": "screenshot", "arguments": {"url": "https://example.org"},
         "result": {"ok": True, "url": "https://example.org", "title": "Example",
                    "screenshot_path": "screenshots/site_segment_00.png",
                    "full_page_screenshot_path": "screenshots/site.png",
                    "coverage": {"visual_input_paths": ["screenshots/site_segment_00.png", "screenshots/site_segment_06.png"],
                                 "segments": []}}},
        {"step": 2, "tool": "analyze_visual",
         "arguments": {"screenshot_path": "screenshots/site_segment_00.png"},
         "result": {"ok": True, "analysis": {"style": "verified editorial", "layout": "hero and cards"},
                    "visual_evidence": {"analysis_status": "partial_or_unverified",
                                        "full_page_visual_analysis": False,
                                        "analyzed_segments": [
                                            {"segment_id": "segment_00", "screenshot_path": "screenshots/site_segment_00.png",
                                             "page_interval": [0, 900], "observation": "Hero"},
                                            {"segment_id": "segment_06", "screenshot_path": "screenshots/site_segment_06.png",
                                             "page_interval": [4800, 5700], "observation": "Cards"}]}}},
        {"step": 3, "tool": "inspect_frontend", "arguments": {"url": "https://example.org"},
         "result": {"ok": True, "url": "https://example.org", "framework": {"name": "unknown", "confidence": "unknown"},
                    "libraries": [], "frontend_clues": {"scripts": [], "css": ["transition"]},
                    "animation_clues": [], "motion_css": {"keyframes": [], "transitions": [], "omitted": []}}},
    ]


class ResearchAssetTests(unittest.TestCase):
    def test_verified_results_override_model_visual_claims(self):
        grounded = ground_case_in_history(
            {"url": "https://example.org/", "title": "", "visual": {"style": "invented"},
             "frontend": {"framework": {"name": "Invented.js"}},
             "replication": {"prompt": "Build a similar page", "difficulty": "medium"}},
            sample_history(), run_id="run_mock")
        self.assertTrue(grounded["ok"])
        case = grounded["case"]
        self.assertEqual(case["title"], "Example")
        self.assertEqual(case["visual"]["style"], "verified editorial")
        self.assertEqual(case["frontend"]["framework"]["name"], "unknown")
        self.assertEqual(case["visual"]["segment_observations"][1]["segment_id"], "segment_06")
        self.assertEqual(case["replication"]["evidence_provenance"]["run_id"], "run_mock")
        self.assertEqual(case["replication"]["evidence_provenance"]["source_steps"]["analyze_visual"], 2)

    def test_different_url_or_no_analysis_is_rejected(self):
        self.assertEqual(ground_case_in_history({"url": "https://other.example"}, sample_history())["error"],
                         "unverified_case_evidence")
        history = [sample_history()[0]]
        self.assertEqual(ground_case_in_history({"url": "https://example.org"}, history)["error"],
                         "unverified_case_evidence")

    def test_requested_url_alias_accepts_canonical_redirect(self):
        history = sample_history()
        history[0]["result"]["url"] = "https://www.example.org/"
        history[0]["result"]["final_url"] = "https://www.example.org/"
        history[2]["result"]["url"] = "https://www.example.org/"
        grounded = ground_case_in_history({"url": "https://example.org"}, history)
        self.assertTrue(grounded["ok"])
        self.assertEqual(grounded["case"]["url"], "https://www.example.org")

    def test_dispatcher_never_calls_storage_for_unverified_model_case(self):
        state = AgentState(goal="research", run_id="run_mock")
        state.history = [sample_history()[0]]
        with patch("agent.loop.save_case") as storage:
            result = _run_tool("save_case", {"case": {"url": "https://example.org", "visual": {"style": "invented"}}}, state)
        storage.assert_not_called()
        self.assertFalse(result["ok"])
        self.assertEqual(result["error"], "unverified_case_evidence")

    def test_dispatcher_passes_grounded_case_and_provenance(self):
        state = AgentState(goal="research", run_id="run_mock", history=sample_history())
        with patch("agent.loop.save_case", return_value={"ok": True, "saved": True, "case_id": "case_mock"}) as storage:
            result = _run_tool("save_case", {"case": {"url": "https://example.org", "visual": {"style": "invented"}}}, state)
        persisted = storage.call_args.kwargs["case"]
        self.assertEqual(persisted["visual"]["style"], "verified editorial")
        self.assertIn("analyze_visual", result["evidence_tools"])
        self.assertTrue(persisted["replication"]["evidence_provenance"]["grounded_before_persistence"])


if __name__ == "__main__":
    unittest.main()
