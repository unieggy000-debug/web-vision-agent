"""Build a persisted research asset from verified tool results in one Agent run."""

from __future__ import annotations

from copy import deepcopy
from typing import Any

from tools.memory import normalize_url
from tools.security import redact_data


EVIDENCE_TOOLS = {"analyze_visual", "inspect_interaction", "inspect_frontend"}


def _result(item: dict[str, Any]) -> dict[str, Any]:
    value = item.get("result")
    return value if isinstance(value, dict) and value.get("ok") else {}


def _paths_from_capture(result: dict[str, Any]) -> set[str]:
    paths = {
        str(result.get("screenshot_path") or ""),
        str(result.get("full_page_screenshot_path") or ""),
    }
    coverage = result.get("coverage") if isinstance(result.get("coverage"), dict) else {}
    paths.update(str(path) for path in (coverage.get("visual_input_paths") or []) if path)
    for segment in coverage.get("segments") or []:
        if isinstance(segment, dict) and segment.get("screenshot_path"):
            paths.add(str(segment["screenshot_path"]))
    return {path for path in paths if path}


def _flat_interaction_screenshots(value: object) -> list[str]:
    paths: list[str] = []
    for item in value if isinstance(value, list) else []:
        if isinstance(item, str):
            paths.append(item)
        elif isinstance(item, dict):
            for key in ("before", "after"):
                if item.get(key):
                    paths.append(str(item[key]))
    return paths


def _url_aliases(item: dict[str, Any], result: dict[str, Any]) -> set[str]:
    """Return requested and final URL aliases for one verified tool result."""
    args = item.get("arguments") if isinstance(item.get("arguments"), dict) else {}
    values = (args.get("url"), result.get("requested_url"), result.get("url"), result.get("final_url"))
    return {normalized for value in values if (normalized := normalize_url(str(value or "")))}


def ground_case_in_history(
    case: dict[str, Any],
    history: list[dict[str, Any]],
    *,
    run_id: str = "",
) -> dict[str, Any]:
    """Hydrate model-authored metadata with actual matching run evidence.

    The model may propose title/replication text, but visual, interaction,
    frontend, screenshots and coverage are sourced from successful tools.
    """
    if not isinstance(case, dict):
        return {"ok": False, "error": "missing_case"}
    target = normalize_url(str(case.get("url") or ""))
    if not target:
        return {"ok": False, "error": "invalid_case_url"}

    captures: list[tuple[dict[str, Any], dict[str, Any]]] = []
    titles: list[str] = []
    for item in history or []:
        if not isinstance(item, dict):
            continue
        result = _result(item)
        if not result:
            continue
        tool = str(item.get("tool") or "")
        if tool in {"open", "screenshot"} and target in _url_aliases(item, result):
            if result.get("title"):
                titles.append(str(result["title"]))
            if tool == "screenshot":
                captures.append((item, result))

    capture_paths: set[str] = set()
    for _, result in captures:
        capture_paths.update(_paths_from_capture(result))

    visual_item = None
    interaction_item = None
    frontend_item = None
    for item in history or []:
        if not isinstance(item, dict):
            continue
        result = _result(item)
        if not result:
            continue
        tool = str(item.get("tool") or "")
        args = item.get("arguments") if isinstance(item.get("arguments"), dict) else {}
        if tool == "analyze_visual" and str(args.get("screenshot_path") or "") in capture_paths:
            visual_item = (item, result)
        elif tool in {"inspect_interaction", "inspect_frontend"}:
            if target in _url_aliases(item, result):
                if tool == "inspect_interaction":
                    interaction_item = (item, result)
                else:
                    frontend_item = (item, result)

    verified = [name for name, item in (
        ("analyze_visual", visual_item),
        ("inspect_interaction", interaction_item),
        ("inspect_frontend", frontend_item),
    ) if item]
    if not verified:
        return {"ok": False, "error": "unverified_case_evidence",
                "detail": "Run a matching analysis tool before save_case."}

    grounded = deepcopy(case)
    canonical_url = target
    for _, capture in captures:
        final_url = normalize_url(str(capture.get("final_url") or capture.get("url") or ""))
        if final_url:
            canonical_url = final_url
    grounded["url"] = canonical_url
    if not str(grounded.get("title") or "").strip() and titles:
        grounded["title"] = titles[-1]

    screenshots: list[str] = []
    for _, capture in captures:
        screenshots.extend(sorted(_paths_from_capture(capture)))

    source_steps: dict[str, int] = {}
    if visual_item:
        item, result = visual_item
        grounded["visual"] = deepcopy(result.get("analysis") or {})
        evidence = result.get("visual_evidence") if isinstance(result.get("visual_evidence"), dict) else {}
        grounded["visual"]["analysis_coverage"] = deepcopy(evidence)
        grounded["visual"]["segment_observations"] = [
            {key: segment.get(key) for key in ("segment_id", "screenshot_path", "page_interval", "observation")}
            for segment in evidence.get("analyzed_segments") or [] if isinstance(segment, dict)
        ]
        screenshots.extend(
            str(segment.get("screenshot_path"))
            for segment in evidence.get("analyzed_segments") or []
            if isinstance(segment, dict) and segment.get("screenshot_path")
        )
        source_steps["analyze_visual"] = int(item.get("step") or 0)

    if interaction_item:
        item, result = interaction_item
        observations = result.get("observations") if isinstance(result.get("observations"), dict) else {}
        grounded["interaction"] = {
            "scroll": str(observations.get("scroll") or ""),
            "hover": str(observations.get("hover") or ""),
            "cursor": str(observations.get("cursor") or ""),
            "transition": str(observations.get("transition") or ""),
            "visual_analysis": deepcopy(result.get("visual_analysis") or []),
        }
        screenshots.extend(_flat_interaction_screenshots(result.get("screenshots")))
        source_steps["inspect_interaction"] = int(item.get("step") or 0)

    if frontend_item:
        item, result = frontend_item
        grounded["frontend"] = {
            key: deepcopy(result.get(key))
            for key in ("framework", "libraries", "frontend_clues", "animation_clues", "motion_css")
            if result.get(key) is not None
        }
        source_steps["inspect_frontend"] = int(item.get("step") or 0)

    grounded["screenshots"] = list(dict.fromkeys(path for path in screenshots if path))
    replication = grounded.get("replication") if isinstance(grounded.get("replication"), dict) else {}
    replication = deepcopy(replication)
    replication["evidence_provenance"] = {
        "run_id": run_id or None,
        "verified_tools": verified,
        "source_steps": source_steps,
        "grounded_before_persistence": True,
    }
    grounded["replication"] = replication
    return {"ok": True, "case": redact_data(grounded),
            "verified_tools": verified, "source_steps": source_steps}
