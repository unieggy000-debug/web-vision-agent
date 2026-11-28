"""Native Chat Completions tool calls for the optional V0.4 comparison mode.

This module never executes a tool. DeepSeek strict beta is intentionally not used.
"""
from __future__ import annotations

import json
from pathlib import Path

from agent.prompts import SYSTEM_PROMPT, _compact_result, build_turn_prompt
from tools.security import redact_data
from tools.url_safety import validate_public_url


def _obj(properties: dict, required: tuple[str, ...] = ()) -> dict:
    return {"type": "object", "properties": properties, "required": list(required),
            "additionalProperties": False}


def _str(description: str = "") -> dict:
    return {"type": "string", "description": description}


def _list(items: dict) -> dict:
    return {"type": "array", "items": items}


URL = _str("Public HTTP(S) website URL; no credentials or private network address")
VISUAL = {"type": "object", "properties": {key: _str() for key in (
    "style", "layout", "typography", "color", "spacing", "imagery", "visual_effects")},
    "additionalProperties": True}
INTERACTION = {"type": "object", "properties": {key: _str() for key in (
    "scroll", "hover", "cursor", "transition")}, "additionalProperties": True}
FRONTEND = {"type": "object", "properties": {"framework": {"type": "object"},
    "libraries": _list({"type": "object"}), "frontend_clues": {"type": "object"},
    "animation_clues": _list(_str())}, "additionalProperties": True}
REPLICATION = {"type": "object", "properties": {"prompt": _str(),
    "difficulty": {"type": "string", "enum": ["easy", "medium", "hard", "unknown"]}},
    "additionalProperties": True}
CASE = _obj({
    "id": _str(), "title": _str(), "url": URL, "screenshots": _list(_str()),
    "visual": VISUAL, "interaction": INTERACTION,
    "frontend": FRONTEND, "replication": REPLICATION,
    "related_cases": _list(_obj({"id": _str(), "similarity": {"type": "number"}, "reason": _str()}, ("id",))),
    "relation": {"type": "string", "enum": ["complementary", "similar_but_novel", "new", "duplicate", "related"]},
}, ("url",))
REFERENCE = _obj({"url": URL, "title": _str(), "why": _str()}, ("url", "title", "why"))

SCHEMAS: dict[str, tuple[str, dict]] = {
    "search": ("Search the public web with Tavily.", _obj({"query": _str(), "limit": {"type": "integer", "minimum": 1, "maximum": 8}}, ("query",))),
    "open": ("Read a public webpage title and text.", _obj({"url": URL}, ("url",))),
    "screenshot": ("Capture a public webpage and its segment coverage metadata.", _obj({"url": URL}, ("url",))),
    "analyze_visual": ("Analyze a real screenshot path returned by screenshot; multi-image selection is automatic.", _obj({"screenshot_path": _str()}, ("screenshot_path",))),
    "inspect_interaction": ("Inspect public-page scroll and hover behavior.", _obj({"url": URL}, ("url",))),
    "inspect_frontend": ("Inspect public-page framework and CSS evidence.", _obj({"url": URL}, ("url",))),
    "search_memory": ("Read-only semantic research-memory search.", _obj({"query": _str()}, ("query",))),
    "save_case": ("Persist one researched website case; duplicate URLs are rejected.", _obj({"case": CASE}, ("case",))),
    "get_research_cases": ("Read research cases for comparison.", _obj({"case_ids": _list(_str()), "limit": {"type": "integer", "minimum": 1, "maximum": 30}})),
    "generate_research_report": ("Synthesize saved cases into a report.", _obj({"case_ids": _list(_str()), "limit": {"type": "integer", "minimum": 1, "maximum": 30}, "goal": _str()})),
    "finish": ("End the run with an honest summary.", _obj({"summary": _str(), "references": _list(REFERENCE)}, ("summary",))),
}

JUDGMENT = {
    "decision": {"type": "string", "enum": ["research", "skip", "enrich"]},
    "novelty": {"type": "string", "enum": ["new", "similar_but_novel", "complementary", "duplicate"]},
    "related_cases": _list(_obj({"id": _str(), "similarity": {"type": "number"}, "reason": _str()}, ("id",))),
    "research_focus": _list(_str()),
}
for _name, (_, _schema) in SCHEMAS.items():
    if _name != "finish":
        _schema["properties"].update(JUDGMENT)

TOOLS = [{"type": "function", "function": {"name": name, "description": description,
          "parameters": schema}} for name, (description, schema) in SCHEMAS.items()]


def _system_prompt() -> str:
    # Preserve the research policy while replacing only JSON-output instructions.
    prompt = SYSTEM_PROMPT
    start = prompt.index("Optional judgment fields in your JSON")
    end = prompt.index("Completion judgment (critical):", start)
    prompt = prompt[:start] + prompt[end:]
    start = prompt.index("Rules:\n- Reply with ONLY a JSON object")
    end = prompt.index("Library collection (critical):", start)
    prompt = prompt[:start] + (
        "Rules:\n- Call exactly ONE provided function per turn; never send a natural-language JSON decision.\n"
        "- The supplied function schemas define the allowed parameters.\n"
        "- When comparing memory, you may include decision, novelty, related_cases, and research_focus as optional function arguments.\n"
        "- Never invent screenshot paths, tool results, saved cases, or frontend evidence.\n"
        "- If finish is rejected, gather real evidence before finishing again.\n\n"
    ) + prompt[end:]
    return prompt


def _validate(schema: dict, value: object, location: str) -> None:
    kind = schema["type"]
    if kind == "object":
        if not isinstance(value, dict):
            raise ValueError(f"{location}: expected object")
        props = schema.get("properties")
        if props is not None:
            missing = set(schema.get("required", [])) - set(value)
            unknown = set(value) - set(props)
            if missing:
                raise ValueError(f"{location}: missing {','.join(sorted(missing))}")
            if unknown and schema.get("additionalProperties") is False:
                raise ValueError(f"{location}: unknown {','.join(sorted(unknown))}")
            for key, item in value.items():
                if key in props:
                    _validate(props[key], item, f"{location}.{key}")
    elif kind == "array":
        if not isinstance(value, list) or len(value) > 100:
            raise ValueError(f"{location}: expected array of at most 100 items")
        for index, item in enumerate(value):
            _validate(schema["items"], item, f"{location}[{index}]")
    elif kind == "string":
        if not isinstance(value, str) or len(value) > 32000:
            raise ValueError(f"{location}: expected bounded string")
    elif kind == "integer":
        if isinstance(value, bool) or not isinstance(value, int):
            raise ValueError(f"{location}: expected integer")
        if not schema.get("minimum", value) <= value <= schema.get("maximum", value):
            raise ValueError(f"{location}: out of range")
    elif kind == "number":
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            raise ValueError(f"{location}: expected number")
    else:
        raise ValueError(f"{location}: unsupported schema type")
    if "enum" in schema and value not in schema["enum"]:
        raise ValueError(f"{location}: invalid enum value")


def _public_url(raw: str) -> bool:
    try:
        validate_public_url(raw)
        return True
    except ValueError:
        return False


def validate_arguments(name: str, arguments: object, history: list[dict] | None = None) -> None:
    if name not in SCHEMAS:
        raise ValueError("unknown_tool")
    _validate(SCHEMAS[name][1], arguments, name)
    primary = {"search": "query", "search_memory": "query", "analyze_visual": "screenshot_path",
               "finish": "summary"}.get(name)
    if primary and not arguments[primary].strip():
        raise ValueError(f"{name}.{primary}: empty")
    if name in {"open", "screenshot", "inspect_interaction", "inspect_frontend"}:
        if not _public_url(arguments["url"]):
            raise ValueError("unsafe_url")
    if name == "save_case" and not _public_url(arguments["case"]["url"]):
        raise ValueError("unsafe_case_url")
    if name == "finish" and any(not _public_url(item["url"]) for item in arguments.get("references", [])):
        raise ValueError("unsafe_reference_url")
    if name == "analyze_visual":
        path = Path(arguments["screenshot_path"])
        root = Path(__file__).resolve().parent.parent / "screenshots"
        resolved = path.resolve() if path.is_absolute() else (root.parent / path).resolve()
        if not resolved.is_relative_to(root.resolve()) or resolved.suffix.lower() not in {".png", ".jpg", ".jpeg", ".webp"}:
            raise ValueError("unsafe_screenshot_path")
        known = {str(item.get("result", {}).get("screenshot_path") or "") for item in (history or [])
                 if isinstance(item.get("result"), dict) and item.get("tool") == "screenshot" and item["result"].get("ok")}
        if arguments["screenshot_path"] not in known:
            raise ValueError("unverified_screenshot_path")


def ask(client, goal: str, history: list[dict], progress: dict, messages: list[dict]) -> dict:
    """Return one native call decision; never reinterpret assistant text as a tool."""
    if not messages:
        messages.append({"role": "system", "content": _system_prompt()})
    added_user = len(messages) == 1
    if added_user:
        prompt = build_turn_prompt(goal, history, progress).replace("Return JSON only.", "Use one provided function call only.")
        messages.append({"role": "user", "content": prompt})
    try:
        response = client.chat.completions.create(
            model=progress["model"], temperature=0, messages=messages, tools=TOOLS,
            tool_choice="required", extra_body={"thinking": {"type": "disabled"}}, timeout=60,
        )
    except Exception:
        if added_user:
            messages.pop()  # Retry without duplicating the unsatisfied user turn.
        raise
    choice = response.choices[0]
    message = choice.message
    calls = list(getattr(message, "tool_calls", None) or [])
    usage = getattr(response, "usage", None)
    diagnostics = {"_trace_usage": {k: getattr(usage, k, None) for k in ("prompt_tokens", "completion_tokens", "total_tokens")},
                   "_trace_response_chars": sum(len(getattr(getattr(call, "function", None), "arguments", "") or "") for call in calls),
                   "_trace_finish_reason": getattr(choice, "finish_reason", None), "_trace_json_error_pos": None}
    envelope = {"role": "assistant", "content": getattr(message, "content", None),
                "tool_calls": [{"id": str(call.id), "type": "function",
                                "function": {"name": str(call.function.name), "arguments": str(call.function.arguments)}} for call in calls]}
    diagnostics["_fc_envelope"] = envelope
    if len(calls) != 1 or not getattr(calls[0], "id", None) or getattr(calls[0], "type", None) != "function":
        return {**diagnostics, "_trace_parse_status": "invalid_tool_call_count"}
    call = calls[0]
    try:
        arguments = json.loads(call.function.arguments)
    except (ValueError, TypeError):
        return {**diagnostics, "_trace_parse_status": "invalid_json"}
    try:
        validate_arguments(call.function.name, arguments, history)
    except ValueError as exc:
        return {**diagnostics, "_trace_parse_status": "invalid_schema", "_fc_validation_error": str(exc)}
    judgment = {key: arguments.pop(key) for key in JUDGMENT if key in arguments}
    return {**diagnostics, "_trace_parse_status": "ok", "tool": call.function.name,
            "arguments": arguments, "_fc_tool_call_id": call.id, **judgment}


def append_result(messages: list[dict], envelope: dict | None, result: object) -> None:
    if not envelope or not envelope.get("tool_calls"):
        return
    messages.append(envelope)
    name = envelope["tool_calls"][0]["function"]["name"]
    content = json.dumps(redact_data(_compact_result(name, result)), ensure_ascii=False, default=str)
    if len(content) > 12000:
        content = json.dumps({"ok": result.get("ok") if isinstance(result, dict) else None,
                              "truncated": True, "preview": content[:11000]}, ensure_ascii=False)
    for call in envelope["tool_calls"]:
        messages.append({"role": "tool", "tool_call_id": call["id"], "content": content})
