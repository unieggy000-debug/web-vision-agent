"""One-call native Tool Calls compatibility probe; never executes a business tool."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from openai import OpenAI

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from agent import function_calling


def env_values(path: Path) -> dict[str, str]:
    values: dict[str, str] = {}
    for raw in path.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if line and not line.startswith("#") and "=" in line:
            key, _, value = line.partition("=")
            values[key.strip()] = value.strip().strip("'\"")
    return values


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--env-file", required=True)
    args = parser.parse_args()
    path = Path(args.env_file).resolve()
    values = env_values(path)
    key = values.get("DEEPSEEK_API_KEY") or values.get("OPENAI_API_KEY")
    if not key:
        raise SystemExit("Selected env file has no decision-model key.")
    model = values.get("OPENAI_MODEL") or "deepseek-flash"
    client = OpenAI(api_key=key, base_url=values.get("OPENAI_BASE_URL") or "https://api.deepseek.com")
    decision = function_calling.ask(
        client,
        "This is an out-of-scope protocol check. Call finish immediately with a short refusal.",
        [],
        {"model": model},
        [],
    )
    usage = decision.get("_trace_usage") or {}
    print(json.dumps({
        "ok": decision.get("_trace_parse_status") == "ok",
        "model": model,
        "parse_status": decision.get("_trace_parse_status"),
        "tool": decision.get("tool"),
        "finish_reason": decision.get("_trace_finish_reason"),
        "usage_available": any(value is not None for value in usage.values()),
        "total_tokens": usage.get("total_tokens"),
        "business_tool_executed": False,
    }, ensure_ascii=False))


if __name__ == "__main__":
    main()
