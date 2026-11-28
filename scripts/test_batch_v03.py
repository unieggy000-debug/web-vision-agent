"""Offline regression tests for batch boundaries and Trace; no API calls."""
import json
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from agent.batch import run_batch, run_worker, validate_tasks
from reports import trace
from tools.memory import save_case


class BatchV03Tests(unittest.TestCase):
    def test_validation_rejects_duplicate_ids(self):
        tasks = [{"task_id": "a", "goal": "research A"},
                 {"task_id": "a", "goal": "research B"}]
        with self.assertRaises(ValueError):
            validate_tasks(tasks)

    def test_validation_rejects_unbounded_batch_and_unsafe_url(self):
        with self.assertRaises(ValueError):
            validate_tasks([{"goal": "go"}] * 101)
        with self.assertRaises(ValueError):
            validate_tasks([{"goal": "go", "target_url": "file:///etc/passwd"}])

    def test_dry_run_never_calls_subprocess(self):
        with patch("agent.batch.subprocess.run") as mock:
            output = run_batch([{"task_id": "a", "goal": "research example.com"}])
            self.assertEqual(output["mode"], "dry_run")
            mock.assert_not_called()

    def test_live_requires_isolated_file(self):
        with self.assertRaises(ValueError):
            run_batch([{"goal": "research example.com"}], execute=True, env_file=None)

    def test_live_rejects_same_project_with_url_variation(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / ".env").write_text("SUPABASE_URL=https://Project.supabase.co/\n", encoding="utf-8")
            test_env = root / "test.env"
            test_env.write_text("SUPABASE_URL=https://project.supabase.co\nSUPABASE_KEY=dummy\n", encoding="utf-8")
            with patch("agent.batch.ROOT", root):
                with patch("agent.batch.BATCH_DIR", root / "batches"):
                    with self.assertRaisesRegex(ValueError, "must be different"):
                        run_batch([{"goal": "research example.com"}], execute=True, env_file=test_env)
            self.assertFalse((root / "batches").exists())

    def test_live_rejects_existing_test_case_before_agent_launch(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / ".env").write_text("SUPABASE_URL=https://prod.supabase.co\n", encoding="utf-8")
            test_env = root / "test.env"
            test_env.write_text("SUPABASE_URL=https://test.supabase.co\nSUPABASE_KEY=dummy\n", encoding="utf-8")
            with patch("agent.batch.ROOT", root), patch("agent.batch.BATCH_DIR", root / "batches"):
                with patch("supabase.create_client") as make_client, patch("agent.batch.subprocess.run") as worker:
                    make_client.return_value.table.return_value.select.return_value.eq.return_value.limit.return_value.execute.return_value.data = [{"id": "old"}]
                    with self.assertRaisesRegex(ValueError, "already exists"):
                        run_batch([{"task_id": "V02-002", "goal": "research", "target_url": "https://vercel.com/"}],
                                  execute=True, env_file=test_env)
                    worker.assert_not_called()
                    self.assertFalse((root / "batches").exists())

    def test_worker_log_excludes_raw_agent_output(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            result_path = root / "a.result.json"
            result_path.write_text(json.dumps({"run_id": "run_test", "stop_status": "finished"}), encoding="utf-8")
            with patch("agent.batch.ROOT", root), patch("agent.batch.subprocess.run") as mocked:
                mocked.return_value.returncode = 0
                result = run_worker(root, "batch_test", {"task_id": "a", "goal": "secret goal", "target_url": ""}, 60, root / "test.env")
                self.assertEqual(mocked.call_args.kwargs["stdout"], __import__("subprocess").DEVNULL)
                self.assertNotIn("secret goal", mocked.call_args.args[0])
                self.assertEqual(mocked.call_args.kwargs["input"], "secret goal")
            self.assertEqual(result["status"], "finished")
            self.assertNotIn("secret goal", (root / "a.log").read_text(encoding="utf-8"))

    def test_timeout_cannot_be_reported_as_finished(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "a.result.json").write_text(json.dumps({"stop_status": "finished"}), encoding="utf-8")
            with patch("agent.batch.ROOT", root), patch("agent.batch.subprocess.run", side_effect=subprocess.TimeoutExpired("worker", 30)):
                result = run_worker(root, "batch_test", {"task_id": "a", "goal": "goal", "target_url": ""}, 30, root / "test.env")
            self.assertEqual(result["status"], "timeout")
            self.assertFalse(result["technical_finish"])

    def test_trace_isolated_by_run_id(self):
        with tempfile.TemporaryDirectory() as tmp:
            with patch.object(trace, "TRACE_DIR", Path(tmp)):
                a = trace.TraceWriter("run_a", task_id="a", batch_id="batch1")
                b = trace.TraceWriter("run_b", task_id="b", batch_id="batch1")
                with a.span("tool", "open", 1) as span:
                    span.add(ok=True)
                with b.span("llm", "decision", 1) as span:
                    span.add(prompt_tokens=3, completion_tokens=4, total_tokens=7)
                a.finish("finished", 1, 1)
                rows_a = [json.loads(x) for x in a.path.read_text(encoding="utf-8").splitlines()]
                rows_b = [json.loads(x) for x in b.path.read_text(encoding="utf-8").splitlines()]
                self.assertTrue(all(x["task_id"] == "a" for x in rows_a))
                self.assertTrue(all(x["task_id"] == "b" for x in rows_b))
                self.assertEqual(rows_b[1]["total_tokens"], 7)
                self.assertEqual(rows_b[1]["name"], "decision")

    def test_trace_does_not_record_unknown_tool_name_or_payload(self):
        with tempfile.TemporaryDirectory() as tmp:
            with patch.object(trace, "TRACE_DIR", Path(tmp)):
                writer = trace.TraceWriter("run_safe")
                with writer.span("tool", "secret-tool-name", 1):
                    pass
                writer.emit({"event": "custom", "raw_arguments": "credential-value"})
                content = writer.path.read_text(encoding="utf-8")
                self.assertNotIn("secret-tool-name", content)
                self.assertNotIn("credential-value", content)
                self.assertIn("unknown_tool", content)

    def test_duplicate_case_never_rewrites_embedding(self):
        case = {"url": "https://example.com/", "visual": {"style": "minimal"}}
        with patch("tools.memory._find_by_url", return_value={"id": "case_existing"}):
            with patch("tools.memory.get_supabase") as database, patch("tools.memory.update_case_embedding") as embedding:
                result = save_case(case)
        self.assertEqual(result["reason"], "duplicate_url")
        self.assertEqual(result["existing_case_id"], "case_existing")
        self.assertIsNone(result["embedding_ok"])
        database.assert_not_called()
        embedding.assert_not_called()


if __name__ == "__main__":
    unittest.main()
