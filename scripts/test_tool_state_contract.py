"""Regression tests for the per-run frontend cache and tool failure state."""

from __future__ import annotations

import json
import sys
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from agent.loop import _run_tool, run_agent
from agent.state import AgentState


def test_frontend_cache_is_per_run() -> None:
    first = AgentState()
    second = AgentState()
    assert first.frontend_motion_by_url == {}
    assert second.frontend_motion_by_url == {}
    assert first.frontend_motion_by_url is not second.frontend_motion_by_url


def test_inspect_then_save_uses_cache() -> None:
    state = AgentState()
    motion = {
        "keyframes": [
            {
                "name": "fade",
                "css": "@keyframes fade { from {opacity:0} to {opacity:1} }",
                "used_by": [".hero"],
            }
        ],
        "transitions": [],
        "omitted": [],
    }
    inspected = {"ok": True, "url": "https://example.com/", "motion_css": motion}
    captured: dict = {}

    def fake_save(case=None):
        captured["case"] = case
        return {"ok": True, "id": "case_test"}

    with patch("agent.loop.inspect_frontend", return_value=inspected):
        result = _run_tool("inspect_frontend", {"url": "https://example.com"}, state)
    assert result["ok"] is True
    assert state.frontend_motion_by_url["https://example.com"] == motion
    state.history.append({"step": 1, "tool": "inspect_frontend",
                          "arguments": {"url": "https://example.com"}, "result": inspected})

    case = {"url": "https://example.com", "title": "Example"}
    with patch("agent.loop.save_case", side_effect=fake_save):
        saved = _run_tool("save_case", {"case": case}, state)
    assert saved["ok"] is True
    assert captured["case"]["frontend"]["motion_css"] == motion
    assert captured["case"]["replication"]["evidence_provenance"]["verified_tools"] == ["inspect_frontend"]


def test_tool_exception_is_diagnostic_and_persisted() -> None:
    decision = {
        "tool": "inspect_frontend",
        "arguments": {"url": "https://example.com"},
        "thought": "inspect implementation",
    }
    with patch("agent.loop._ask_llm", return_value=decision):
        with patch("agent.loop._run_tool", side_effect=RuntimeError("diagnostic boom")):
            with patch("agent.loop._api_key", return_value="test"):
                with patch("agent.loop.OpenAI"):
                    with patch("agent.loop._model", return_value="test-model"):
                        state = run_agent("diagnose tool failure")

    assert state.stop_status == "tool_error"
    assert state.final_result and state.final_result["ok"] is False
    assert state.final_result["tool"] == "inspect_frontend"
    assert "RuntimeError: diagnostic boom" in state.final_result["error"]
    assert state.history[-1]["result"]["status"] == "tool_error"
    assert state.artifact_path

    artifact = json.loads((ROOT / state.artifact_path).read_text(encoding="utf-8"))
    assert artifact["stop_status"] == "tool_error"
    assert artifact["ok"] is False
    assert artifact["tool_trace"][-1] == {
        "step": 1,
        "tool": "inspect_frontend",
        "ok": False,
    }
    assert artifact["trace_path"] == state.trace_path
    trace_rows = [json.loads(row) for row in (ROOT / state.trace_path).read_text(encoding="utf-8").splitlines()]
    assert [row["event"] for row in trace_rows] == ["run_start", "span", "span", "run_end"]
    assert trace_rows[2]["name"] == "inspect_frontend"
    assert trace_rows[2]["ok"] is False
    assert trace_rows[-1]["stop_status"] == "tool_error"


def main() -> None:
    test_frontend_cache_is_per_run()
    test_inspect_then_save_uses_cache()
    test_tool_exception_is_diagnostic_and_persisted()
    print("ALL TOOL STATE CONTRACT TESTS PASSED")


if __name__ == "__main__":
    main()
