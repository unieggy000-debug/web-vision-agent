"""Append-only JSONL structured Traces with deliberately minimal safe metadata.

Each run is its own file. No prompt, page contents, credentials or raw tool
arguments are included. Unsupported/unknown costs remain null.
"""
from __future__ import annotations
import json
import re
import secrets
import threading
import time
from datetime import datetime, timezone
from pathlib import Path
from tools.security import redact_data

ROOT = Path(__file__).resolve().parent.parent
TRACE_DIR = ROOT / "reports" / "traces"
TOOL_NAMES = frozenset({
    "search", "open", "screenshot", "analyze_visual", "inspect_interaction",
    "inspect_frontend", "search_memory", "save_case", "get_research_cases",
    "generate_research_report", "finish",
})


def now_iso():
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds")


class TraceSpan:
    def __init__(self, writer, kind, name, step):
        self.writer, self.kind, self.name, self.step = writer, kind, name, step
        self.span_id = secrets.token_hex(8)
        self.started_at = now_iso()
        self.started_mono = time.monotonic()
        self.details = {}

    def add(self, **safe_details):
        self.details.update(safe_details)

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        self.writer.emit({
            "event": "span", "kind": self.kind, "name": self.name,
            "span_id": self.span_id, "parent_span_id": None,
            "step": self.step, "started_at": self.started_at,
            "ended_at": now_iso(),
            "duration_ms": round((time.monotonic() - self.started_mono) * 1000, 2),
            "ok": exc_type is None and self.details.get("ok") is not False,
            "error_type": exc_type.__name__ if exc_type else None,
            **self.details,
        })
        return False


class TraceWriter:
    ALLOWED = {
        "event", "kind", "name", "step", "at", "started_at", "ended_at",
        "span_id", "parent_span_id", "cost_usd",
        "duration_ms", "ok", "error_type", "schema_version",
        "prompt_tokens", "completion_tokens", "total_tokens", "parse_status",
        "response_chars", "finish_reason", "json_error_pos",
        "tool_mode", "syntax_valid", "schema_valid",
        "stop_status", "saved_case_count", "researched_url_count",
    }

    def __init__(self, run_id, *, task_id="", batch_id=""):
        self.run_id, self.task_id, self.batch_id = run_id, task_id, batch_id
        self._lock = threading.Lock()
        TRACE_DIR.mkdir(parents=True, exist_ok=True)
        safe_run_id = re.sub(r"[^A-Za-z0-9_-]", "_", run_id)
        self.path = TRACE_DIR / f"{safe_run_id}.jsonl"
        try:
            self.relative_path = str(self.path.relative_to(ROOT)).replace("\\", "/")
        except ValueError:
            self.relative_path = str(self.path).replace("\\", "/")
        self.emit({"event": "run_start", "at": now_iso(), "schema_version": 1})

    def emit(self, record):
        row = {
            "run_id": self.run_id, "task_id": self.task_id or None,
            "batch_id": self.batch_id or None,
            **{k: v for k, v in record.items() if k in self.ALLOWED},
        }
        with self._lock, self.path.open("a", encoding="utf-8") as handle:
            handle.write(json.dumps(redact_data(row), ensure_ascii=False) + "\n")

    def span(self, kind, name, step):
        safe_kind = kind if kind in {"llm", "tool"} else "unknown"
        safe_name = "decision" if safe_kind == "llm" else name if name in TOOL_NAMES else "unknown_tool"
        return TraceSpan(self, safe_kind, safe_name, step)

    def finish(self, status, saved_case_count, researched_url_count):
        self.emit({
            "event": "run_end", "at": now_iso(), "stop_status": status,
            "saved_case_count": saved_case_count, "researched_url_count": researched_url_count,
        })
