"""Offline redaction and visual-completion contract; no paid APIs or DB writes."""

import contextlib
import io
import json
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

from agent import loop
from agent.state import AgentState
from reports import generate_report, run_artifact, trace
from tools import memory
from tools.frontend import _detect_framework, _match_libraries
from tools import frontend
from tools.security import redact_data, redact_text, safe_url
from library import session


FAKE_SECRET = "synthetic-only-sentinel-987654321"
PRIVATE_RESOURCE = f"https://u:{FAKE_SECRET}@cdn.example.net/_next/app.js?auth={FAKE_SECRET}#fragment"


def partial_evidence():
    return {"capture_status": "segments_complete", "analysis_status": "partial_or_unverified",
            "full_page_visual_analysis": False, "analyzed_segment_count": 3,
            "valid_segment_count": 13,
            "unanalyzed_intervals": [[900, 4320], [5220, 7970]],
            "analyzed_segments": [{"segment_id": "segment_00", "screenshot_path": "screenshots/mock.png",
                                   "page_interval": [0, 900], "observation": "Hero"}]}


class SecurityCompletionTests(unittest.TestCase):
    def test_url_and_header_redaction(self):
        self.assertEqual(safe_url(PRIVATE_RESOURCE), "https://cdn.example.net/_next/app.js")
        sample = f"script_url: {PRIVATE_RESOURCE} Authorization: Bearer {FAKE_SECRET}\nCookie: sid={FAKE_SECRET}"
        clean = redact_text(sample)
        self.assertNotIn(FAKE_SECRET, clean)
        self.assertNotIn("?auth=", clean)
        self.assertNotIn("#fragment", clean)
        self.assertNotIn("u:", clean)
        self.assertEqual(redact_data({"api_key": FAKE_SECRET})["api_key"], "[redacted]")
        self.assertNotIn(FAKE_SECRET, redact_text(f'{{"api_key": "{FAKE_SECRET}"}}'))
        self.assertNotIn(FAKE_SECRET, redact_text(f"x-api-key: {FAKE_SECRET}"))
        self.assertEqual(safe_url(f"https://example.org/callback?code={FAKE_SECRET}",
                                  keep_public_query=True), "https://example.org/callback")

    def test_framework_evidence_and_case_insert_are_sanitized(self):
        fw = _detect_framework("", {}, [PRIVATE_RESOURCE])
        libs = _match_libraries("", [PRIVATE_RESOURCE], {})
        self.assertEqual(fw["name"], "Next.js")
        self.assertNotIn(FAKE_SECRET, json.dumps([fw, libs]))
        case = {"url": "https://example.org", "screenshots": ["screenshots/mock.png"],
                "visual": {"style": "dark"},
                "frontend": {"framework": fw, "libraries": libs,
                             "frontend_clues": {"scripts": [PRIVATE_RESOURCE],
                                                "dom": [f"link[preload]: {PRIVATE_RESOURCE}"],
                                                "css": [f"background:url({PRIVATE_RESOURCE})"]}}}
        db = MagicMock()
        db.table.return_value.select.return_value.eq.return_value.limit.return_value.execute.return_value.data = []
        with patch.object(memory, "_find_by_url", return_value=None), patch.object(memory, "get_supabase", return_value=db), patch.object(memory, "update_case_embedding", return_value={"ok": True}):
            result = memory.save_case(case=case)
        self.assertTrue(result["saved"])
        inserted = db.table.return_value.insert.call_args.args[0]
        encoded = json.dumps(inserted, ensure_ascii=False)
        self.assertNotIn(FAKE_SECRET, encoded)
        self.assertNotIn("?auth=", encoded)
        self.assertIn("https://cdn.example.net/_next/app.js", encoded)

    def test_frontend_capture_scrubs_script_link_meta_and_css(self):
        page = MagicMock()
        page.url = "https://example.org/"
        page.content.return_value = "<html><main>Test</main></html>"
        page.evaluate.return_value = {
            "scripts": [{"src": PRIVATE_RESOURCE}],
            "links": [{"rel": "preload", "href": PRIVATE_RESOURCE}],
            "meta": [{"name": "authorization", "content": FAKE_SECRET}],
            "globals": {}, "media": {}, "cssCounts": {},
        }
        browser = MagicMock()
        browser.new_page.return_value = page
        playwright = MagicMock()
        playwright.chromium.launch.return_value = browser
        launcher = MagicMock()
        launcher.start.return_value = playwright
        with patch.object(frontend, "sync_playwright", return_value=launcher), \
             patch.object(frontend, "extract_motion_css_from_page", return_value={
                 "keyframes": [], "transitions": [{"selector": ".x", "css": f"background:url({PRIVATE_RESOURCE})"}],
                 "omitted": [],
             }):
            result = frontend.inspect_frontend("https://example.org/")
        self.assertTrue(result["ok"], result.get("error"))
        encoded = json.dumps(result, ensure_ascii=False)
        self.assertNotIn(FAKE_SECRET, encoded)
        self.assertNotIn("?auth=", encoded)
        self.assertEqual(result["frontend_clues"]["scripts"][0], "https://cdn.example.net/_next/app.js")

    def test_artifact_trace_and_reports_never_store_synthetic_secret(self):
        with tempfile.TemporaryDirectory() as temporary:
            directory = Path(temporary)
            state = AgentState(goal=f"Inspect {PRIVATE_RESOURCE}", run_id="run_mock", stop_status="finished")
            state.final_result = {"summary": f"Result uses {PRIVATE_RESOURCE}; " + "detail " * 120}
            state.step = 1
            artifact = run_artifact.build_run_artifact(state)
            self.assertGreater(len(artifact["final_summary"]), 400)
            self.assertFalse(artifact["final_summary_truncated"])
            self.assertNotIn(FAKE_SECRET, json.dumps(artifact))
            with patch.object(run_artifact, "RUNS_DIR", directory):
                written = run_artifact.write_run_artifact(artifact)
            self.assertTrue(written["ok"])
            self.assertNotIn(FAKE_SECRET, (directory / "run_mock.json").read_text(encoding="utf-8"))
            with patch.object(trace, "TRACE_DIR", directory):
                writer = trace.TraceWriter("run_mock")
                writer.emit({"event": "span", "name": PRIVATE_RESOURCE,
                             "error_type": f"Authorization: Bearer {FAKE_SECRET}"})
            self.assertNotIn(FAKE_SECRET, writer.path.read_text(encoding="utf-8"))
            with patch.object(generate_report, "REPORTS_DIR", directory), patch.object(generate_report, "HTML_DIR", directory):
                md = generate_report.write_report_markdown(f"Evidence {PRIVATE_RESOURCE}")
                html = generate_report.write_report_html(f"<p>{PRIVATE_RESOURCE}</p>")
            self.assertNotIn(FAKE_SECRET, md.read_text(encoding="utf-8"))
            self.assertNotIn(FAKE_SECRET, html.read_text(encoding="utf-8"))

    def _run_mocked(self, goal, finish_summary):
        decisions = iter([
            {"tool": "screenshot", "arguments": {"url": "https://example.org"}},
            {"tool": "analyze_visual", "arguments": {"screenshot_path": "screenshots/mock.png"}},
            {"tool": "save_case", "arguments": {"case": {"url": "https://example.org", "visual": {"style": "dark"}}}},
            {"tool": "finish", "arguments": {"summary": finish_summary}},
            {"tool": "finish", "arguments": {"summary": finish_summary}},
        ])
        def tool(name, arguments, state):
            if name == "screenshot":
                return {"ok": True, "url": "https://example.org", "screenshot_path": "screenshots/mock.png"}
            if name == "analyze_visual":
                return {"ok": True, "visual_evidence": partial_evidence(), "analysis": {"style": "dark"}}
            if name == "save_case":
                return {"ok": True, "saved": True, "case_id": "case_mock"}
            return {"ok": True}
        output = io.StringIO()
        with patch.object(loop, "_api_key", return_value="mock"), patch.object(loop, "OpenAI"), \
             patch.object(loop, "TraceWriter"), patch.object(loop, "_finalize_run"), \
             patch.object(loop, "_ask_llm", side_effect=lambda *_: next(decisions)), \
             patch.object(loop, "_run_tool", side_effect=tool), contextlib.redirect_stdout(output):
            state = loop.run_agent(goal)
        return state, output.getvalue()

    def test_representative_research_finishes_with_mandatory_disclosure(self):
        state, log = self._run_mocked("Representative visual research of https://example.org; save case",
                                      f"Research completed; evidence {PRIVATE_RESOURCE}")
        self.assertEqual(state.stop_status, "finished")
        self.assertEqual(state.final_result["completion_scope"], "representative_partial")
        self.assertIn("未分析页面区间", state.final_result["summary"])
        self.assertNotIn(FAKE_SECRET, state.final_result["summary"])
        self.assertNotIn(FAKE_SECRET, log)

    def test_explicit_every_section_stops_as_partial(self):
        state, _ = self._run_mocked("Analyze every section of https://example.org; save case",
                                    "Everything is done")
        self.assertEqual(state.stop_status, "partial_coverage")
        self.assertFalse(state.final_result["ok"])
        self.assertIn("逐段完整", state.final_result["message"])

    def test_overclaim_is_rejected_before_finished(self):
        state, _ = self._run_mocked("Representative visual research of https://example.org; save case",
                                    "已完成整页全部截图的分析")
        self.assertNotEqual(state.stop_status, "finished")
        self.assertEqual(state.last_finish_validation["reason"], "summary_overclaims_visual_coverage")

    def test_library_session_exposes_partial_status_as_failure(self):
        session.reset_session()
        def fake_run(goal, cancel_event=None):
            state = AgentState(goal=goal, run_id="run_partial_mock")
            state.stop_status = "partial_coverage"
            return state
        session.configure_session(run_agent_fn=fake_run, classify_fn=lambda _: {"ok": True})
        try:
            self.assertTrue(session.start_research("Analyze every section")["ok"])
            for _ in range(100):
                current = session.get_session()
                if current["status"] == session.STATUS_FAILED:
                    break
                time.sleep(0.01)
            self.assertEqual(current["status"], session.STATUS_FAILED)
            self.assertEqual(current["stop_status"], "partial_coverage")
            self.assertEqual(current["message_key"], "msg_partial_coverage")
        finally:
            session.reset_session()
            session.configure_session()


if __name__ == "__main__":
    unittest.main()
