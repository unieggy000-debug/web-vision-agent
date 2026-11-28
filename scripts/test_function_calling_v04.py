"""Mock-only native tool-call protocol and safety regression tests."""
import contextlib
import copy
import io
import json
import unittest
from types import SimpleNamespace as NS
from unittest.mock import MagicMock, patch

from agent import function_calling, loop
from agent.state import AgentState
from reports.run_artifact import build_run_artifact


def reply(name, arguments, call_id="call_mock", *, extra=()):
    calls = [NS(id=call_id, type="function", function=NS(name=name, arguments=arguments))]
    calls.extend(extra)
    return NS(choices=[NS(message=NS(content=None, tool_calls=calls), finish_reason="tool_calls")],
              usage=NS(prompt_tokens=10, completion_tokens=5, total_tokens=15))


class FunctionCallingTests(unittest.TestCase):
    def test_schema_covers_dispatcher_and_baseline_unchanged(self):
        self.assertEqual(set(function_calling.SCHEMAS), set(loop.function_calling.SCHEMAS))
        self.assertEqual(len(function_calling.TOOLS), 11)
        client = MagicMock()
        client.chat.completions.create.return_value = reply("finish", '{"summary":"done"}')
        messages = []
        decision = function_calling.ask(client, "research example.org", [], {"model": "deepseek-flash"}, messages)
        self.assertEqual(decision["tool"], "finish")
        request = client.chat.completions.create.call_args.kwargs
        self.assertEqual(request["tool_choice"], "required")
        self.assertNotIn("response_format", request)
        self.assertFalse(any("strict" in item["function"] for item in request["tools"]))
        self.assertIn("Use one provided function call only.", request["messages"][-1]["content"])

    def test_malformed_unknown_multi_and_unsafe_never_dispatch(self):
        client = MagicMock()
        messages = []
        variants = [
            (reply("open", "{"), "invalid_json"),
            (reply("shell", "{}"), "invalid_schema"),
            (reply("open", '{"url":"http://127.0.0.1/admin"}'), "invalid_schema"),
            (reply("open", '{"url":"https://example.org","command":"rm"}'), "invalid_schema"),
            (reply("open", '{"url":"https://example.org"}', extra=(NS(id="call_other", type="function", function=NS(name="finish", arguments='{"summary":"x"}')),)), "invalid_tool_call_count"),
        ]
        for response, status in variants:
            client.chat.completions.create.return_value = response
            decision = function_calling.ask(client, "research", [], {"model": "deepseek-flash"}, messages)
            self.assertEqual(decision["_trace_parse_status"], status)
            self.assertNotIn("tool", decision)
            function_calling.append_result(messages, decision["_fc_envelope"], {"ok": False, "status": "rejected"})
        self.assertEqual(len([m for m in messages if m["role"] == "tool"]), 6)
        for item in messages:
            if item["role"] == "assistant":
                self.assertTrue(all(any(m.get("tool_call_id") == call["id"] for m in messages if m["role"] == "tool") for call in item["tool_calls"]))

    def test_screenshot_must_come_from_prior_real_result(self):
        with self.assertRaisesRegex(ValueError, "unverified_screenshot_path"):
            function_calling.validate_arguments("analyze_visual", {"screenshot_path": "screenshots/guess.png"}, [])
        history = [{"tool": "screenshot", "result": {"ok": True, "screenshot_path": "screenshots/real.png"}}]
        function_calling.validate_arguments("analyze_visual", {"screenshot_path": "screenshots/real.png"}, history)
        with self.assertRaisesRegex(ValueError, "unsafe_screenshot_path"):
            function_calling.validate_arguments("analyze_visual", {"screenshot_path": "../secret.png"}, history)

    def test_optional_novelty_judgment_stays_out_of_business_arguments(self):
        client = MagicMock()
        client.chat.completions.create.return_value = reply("open", json.dumps({
            "url": "https://example.org", "decision": "research", "novelty": "similar_but_novel",
            "research_focus": ["navigation"]}))
        decision = function_calling.ask(client, "research", [], {"model": "deepseek-flash"}, [])
        self.assertEqual(decision["decision"], "research")
        self.assertEqual(decision["novelty"], "similar_but_novel")
        self.assertEqual(decision["arguments"], {"url": "https://example.org"})

    def test_invalid_native_call_stops_without_executing_business_tool(self):
        client = MagicMock()
        client.chat.completions.create.return_value = reply("open", '{"url":"http://localhost/private"}')
        with patch.dict("os.environ", {"AGENT_TOOL_MODE": "function_calling"}), \
             patch.object(loop, "_api_key", return_value="mock"), \
             patch.object(loop, "OpenAI", return_value=client), \
             patch.object(loop, "TraceWriter"), \
             patch.object(loop, "_finalize_run"), \
             patch.object(loop, "_run_tool") as business_tool, \
             contextlib.redirect_stdout(io.StringIO()):
            state = loop.run_agent("Research https://example.org")
        business_tool.assert_not_called()
        self.assertEqual(state.stop_status, "invalid_model_response")
        self.assertEqual(state.tool_call_schema_failures, 2)
        self.assertEqual(client.chat.completions.create.call_count, 2)

    def test_native_messages_result_id_and_finish_validation(self):
        response_a = reply("inspect_frontend", '{"url":"https://example.org"}', "call_frontend")
        response_b = reply("finish", '{"summary":"Research done"}', "call_finish")
        client = MagicMock()
        snapshots = []
        responses = iter([response_a, response_b])
        def create(**kwargs):
            snapshots.append(copy.deepcopy(kwargs["messages"]))
            return next(responses)
        client.chat.completions.create.side_effect = create
        seen = []
        def tool(name, args, state):
            seen.append(name)
            return {"ok": True, "url": args.get("url"), "text": "Test"}
        with patch.dict("os.environ", {"AGENT_TOOL_MODE": "function_calling"}), \
             patch.object(loop, "_api_key", return_value="mock"), \
             patch.object(loop, "OpenAI", return_value=client), \
             patch.object(loop, "TraceWriter"), \
             patch.object(loop, "_finalize_run"), \
             patch.object(loop, "_run_tool", side_effect=tool), \
             contextlib.redirect_stdout(io.StringIO()):
            state = loop.run_agent("Research https://example.org")
        self.assertEqual(state.tool_mode, "function_calling")
        self.assertEqual(seen, ["inspect_frontend", "finish"])
        self.assertEqual(state.stop_status, "finished")
        second_request = snapshots[1]
        self.assertEqual(second_request[-2]["tool_calls"][0]["id"], "call_frontend")
        self.assertEqual(second_request[-1]["tool_call_id"], "call_frontend")
        self.assertEqual(state.token_usage["observed_calls"], 2)

    def test_json_default_uses_original_response_format(self):
        client = MagicMock()
        client.chat.completions.create.return_value = NS(
            choices=[NS(message=NS(content=json.dumps({"tool": "finish", "arguments": {"summary": "done"}})), finish_reason="stop")],
            usage=None)
        with patch.dict("os.environ", {"AGENT_TOOL_MODE": "json"}):
            result = loop._ask_llm(client, "goal", [], {})
        self.assertEqual(result["_trace_parse_status"], "ok")
        self.assertEqual(client.chat.completions.create.call_args.kwargs["response_format"], {"type": "json_object"})

    def test_tool_result_is_bounded_valid_json(self):
        messages = []
        envelope = {"role": "assistant", "content": None, "tool_calls": [
            {"id": "call_big", "type": "function", "function": {"name": "screenshot", "arguments": "{}"}}]}
        function_calling.append_result(messages, envelope, {"ok": True, "coverage": {"bands": ["x" * 1000] * 100}})
        self.assertEqual(messages[1]["tool_call_id"], "call_big")
        self.assertIsInstance(json.loads(messages[1]["content"]), dict)

    def test_run_artifact_identifies_mode_and_schema_failures(self):
        state = AgentState(goal="research", run_id="run_mock", stop_status="invalid_model_response")
        state.tool_mode = "function_calling"
        state.tool_call_schema_failures = 2
        artifact = build_run_artifact(state)
        self.assertEqual(artifact["tool_mode"], "function_calling")
        self.assertEqual(artifact["tool_call_schema_failures"], 2)
        self.assertFalse(artifact["ok"])


if __name__ == "__main__":
    unittest.main()
