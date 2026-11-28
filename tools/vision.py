"""Vision tool — analyze a saved screenshot with DeepSeek multimodal."""

from __future__ import annotations

import base64
import io
import json
import mimetypes
import os
from pathlib import Path

from openai import OpenAI
from PIL import Image
from tools.visual_handoff import evidence_paths, read_capture_coverage

PROJECT_ROOT = Path(__file__).resolve().parent.parent
ENV_PATH = Path(os.environ.get("VISION_AGENT_ENV_FILE") or (PROJECT_ROOT / ".env"))
PLACEHOLDER_KEYS = {"", "your_api_key_here"}
MAX_TALL_SCREENSHOT_HEIGHT = 4096
TALL_SCREENSHOT_CROP_HEIGHT = 2048
MAX_VISUAL_SEGMENTS = 3  # One request: top, middle, bottom; no unreadable full-page downscale.
MAX_VISUAL_OUTPUT_TOKENS = 1600

ANALYSIS_KEYS = (
    "style",
    "layout",
    "typography",
    "color",
    "spacing",
    "imagery",
    "visual_effects",
)

ALLOWED_ANIMATION_TYPES = {
    "scale",
    "opacity",
    "color change",
    "position change",
    "reveal",
    "overlay",
    "sticky navigation",
    "parallax-like movement",
    "transition",
    "none",
    "unknown",
}

VISION_SYSTEM = """
You are a web design visual analyst.
Inspect the supplied screenshot(s) and return ONLY a JSON object with these string fields:
style, layout, typography, color, spacing, imagery, visual_effects.
Also return segment_observations: an array of {segment_id, observation} for each labeled image.

Rules:
- Focus on visual design only (not code, not interaction).
- Be concrete and short (1-3 sentences per field).
- If unsure, say so; do not invent details you cannot see.
- For style, you may mention labels like minimal/editorial/brutalist/futuristic/playful/corporate only when justified.
- Observe layout (hero, grid, columns, cards, nav), typography (serif/sans, hierarchy, weight), color (dominant/accent/contrast), spacing (whitespace/density), imagery (photo/illustration/3D/gradient/texture), visual_effects (blur/grain/glass/shadow/overlay/oversized type).
- No markdown fences. JSON object only.
- Keep global fields as a synthesis of visible regions; attach local details to the correct segment_id.
- If multiple images show repeated fixed/sticky elements, do not count them as distinct sections.
""".strip()

INTERACTION_VISION_SYSTEM = """
You compare BEFORE and AFTER screenshots of the same webpage interaction.
Return ONLY a JSON object with:
changed (boolean),
effect (string),
elements_changed (string),
animation_type (string),
confidence (string: high|medium|low),
evidence (string).

Rules:
- Base every claim ONLY on visible differences between the two images.
- If no clear difference, set changed=false, effect="No obvious visual change detected", animation_type="none".
- When changed is true, write effect as 3-6 sentences: how it looked before, what moved or changed, and how it looked after. Be concrete (what grew, faded, slid, stuck, or uncovered). Do not write a single short label.
- animation_type must be one of: scale, opacity, color change, position change, reveal, overlay, sticky navigation, parallax-like movement, transition, none, unknown.
- Describe visual phenomena only. Do NOT invent libraries or implementation (no GSAP, CSS, WebGL, Three.js guesses). Do not quote CSS or JavaScript.
- Prefer "not detected" / "unknown" over speculation.
- No markdown fences. JSON object only.
""".strip()


def _project_env() -> dict[str, str]:
    values: dict[str, str] = {}
    if not ENV_PATH.exists():
        return values
    for raw in ENV_PATH.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        name, _, value = line.partition("=")
        values[name.strip()] = value.strip().strip("'\"")
    return values


def _api_key() -> str | None:
    key = _project_env().get("DEEPSEEK_API_KEY") or _project_env().get("OPENAI_API_KEY") or ""
    if key in PLACEHOLDER_KEYS:
        return None
    return key


def _model() -> str:
    return _project_env().get("OPENAI_MODEL") or "deepseek-flash"


def _base_url() -> str:
    return _project_env().get("OPENAI_BASE_URL") or "https://api.deepseek.com"


def _resolve_path(screenshot_path: str) -> Path | None:
    raw = (screenshot_path or "").strip()
    if not raw:
        return None
    path = Path(raw)
    if not path.is_absolute():
        path = PROJECT_ROOT / path
    return path


def _to_data_url(path: Path) -> str:
    mime, _ = mimetypes.guess_type(path.name)
    if mime not in {"image/png", "image/jpeg", "image/gif", "image/webp"}:
        mime = "image/png"
    encoded = base64.b64encode(path.read_bytes()).decode("ascii")
    return f"data:{mime};base64,{encoded}"


def _prepare_visual_input(path: Path) -> tuple[str, dict]:
    """Keep the source file intact; crop only over-tall screenshots in memory."""
    with Image.open(path) as image:
        original = {"width": image.width, "height": image.height, "bytes": path.stat().st_size}
        if image.height <= MAX_TALL_SCREENSHOT_HEIGHT:
            return _to_data_url(path), {
                "strategy": "original",
                "original": original,
                "submitted": dict(original),
                "source_preserved": True,
                "visual_coverage_status": "full_image_submitted",
            }

        crop_height = min(TALL_SCREENSHOT_CROP_HEIGHT, image.height)
        cropped = image.crop((0, 0, image.width, crop_height))
        buffer = io.BytesIO()
        cropped.save(buffer, format="PNG")
        payload = buffer.getvalue()
        encoded = base64.b64encode(payload).decode("ascii")
        return f"data:image/png;base64,{encoded}", {
            "strategy": "top_crop_preserve_width",
            "original": original,
            "submitted": {
                "width": cropped.width,
                "height": cropped.height,
                "bytes": len(payload),
            },
            "source_preserved": True,
            "visual_coverage_status": "partial_top_crop",
            "unseen_height_px": image.height - cropped.height,
            "coverage_warning": "Only the top crop is analyzed; lower-page visuals are not verified.",
        }


def _empty_analysis() -> dict[str, str]:
    return {key: "" for key in ANALYSIS_KEYS}


def _normalize_analysis(raw: dict) -> dict[str, str]:
    out = _empty_analysis()
    for key in ANALYSIS_KEYS:
        value = raw.get(key, "")
        if value is None:
            out[key] = ""
        else:
            out[key] = str(value).strip()
    return out


def _fail(screenshot_path: str, error: str) -> dict:
    return {
        "ok": False,
        "screenshot_path": screenshot_path or "",
        "analysis": None,
        "error": error,
    }


def _merge_intervals(intervals: list[list[int]]) -> list[list[int]]:
    merged: list[list[int]] = []
    for start, end in sorted(intervals):
        if merged and start <= merged[-1][1]:
            merged[-1][1] = max(merged[-1][1], end)
        else:
            merged.append([start, end])
    return merged


def _uncovered(intervals: list[list[int]], height: int) -> list[list[int]]:
    gaps: list[list[int]] = []
    cursor = 0
    for start, end in _merge_intervals(intervals):
        if start > cursor:
            gaps.append([cursor, start])
        cursor = max(cursor, end)
    if cursor < height:
        gaps.append([cursor, height])
    return gaps


def _visual_inputs(display_path: str, path: Path) -> tuple[list[dict], dict | None]:
    """Resolve valid viewport images from the capture manifest, not the first-path hint."""
    coverage = read_capture_coverage(str(path))
    if not coverage:
        return [{"segment_id": "single_image", "screenshot_path": display_path,
                 "page_interval": None, "path": path}], None
    valid: list[dict] = []
    for index, segment in enumerate(coverage.get("segments") or []):
        if not isinstance(segment, dict) or segment.get("content_status") != "complete":
            continue
        rel = str(segment.get("screenshot_path") or "")
        candidate = _resolve_path(rel)
        interval = segment.get("scanned_interval")
        if (candidate is None or not candidate.is_file() or not evidence_paths(str(candidate))
                or not isinstance(interval, list) or len(interval) != 2):
            continue
        valid.append({"segment_id": str(segment.get("segment_id") or f"segment_{index:02d}"),
                      "screenshot_path": rel, "page_interval": interval, "path": candidate})
    if not valid:
        raise ValueError("Capture metadata has no valid, present screenshot segments.")
    if (coverage.get("visual_input_scope") == "full_page" and
            path.name.endswith(".png") and "_segment_" not in path.stem):
        return [{"segment_id": "full_page", "screenshot_path": display_path,
                 "page_interval": [0, int(coverage.get("final_page_height") or 0)],
                 "path": path}], coverage
    if len(valid) <= MAX_VISUAL_SEGMENTS:
        return valid, coverage
    # Endpoints plus a page-coordinate midpoint; deterministic and cost bounded.
    midpoint = int(coverage.get("final_page_height") or 0) / 2
    middle = min(range(1, len(valid) - 1),
                 key=lambda i: abs(sum(valid[i]["page_interval"]) / 2 - midpoint))
    return [valid[0], valid[middle], valid[-1]], coverage


def _visual_evidence(inputs: list[dict], coverage: dict | None, observations: list[dict],
                     preprocessings: list[dict]) -> dict:
    allowed = {item["segment_id"] for item in inputs}
    by_id = {str(item.get("segment_id")): item for item in observations
             if isinstance(item, dict) and str(item.get("segment_id")) in allowed}
    analyzed = []
    for item, prep in zip(inputs, preprocessings):
        obs = by_id.get(item["segment_id"], {})
        analyzed.append({"segment_id": item["segment_id"],
                         "screenshot_path": item["screenshot_path"],
                         "page_interval": item["page_interval"],
                         "observation": str(obs.get("observation") or "").strip(),
                         "input_preprocessing": prep["strategy"]})
    height = int(coverage.get("final_page_height") or 0) if coverage else None
    intervals = [x["page_interval"] for x in analyzed if x["page_interval"]]
    gaps = _uncovered(intervals, height) if height is not None else None
    all_segments = int(coverage.get("valid_segment_count") or 0) if coverage else None
    capture_complete = bool(coverage and coverage.get("status") == "segments_complete"
                            and not coverage.get("unscanned_intervals"))
    attributed = all(bool(x["observation"]) for x in analyzed) if len(analyzed) > 1 else True
    all_captured_images_used = bool(coverage and (
        inputs[0]["segment_id"] == "full_page" or len(inputs) == all_segments))
    full = bool(capture_complete and all_captured_images_used and not gaps and attributed and
                all(p["visual_coverage_status"] == "full_image_submitted" for p in preprocessings))
    return {"capture_status": coverage.get("status") if coverage else "unknown",
            "analysis_status": "full_page_analyzed" if full else "partial_or_unverified",
            "full_page_visual_analysis": full,
            "attributed_segment_observations": attributed,
            "final_page_height": height,
            "valid_segment_count": all_segments,
            "analyzed_segment_count": len(analyzed),
            "analyzed_intervals": _merge_intervals(intervals),
            "unanalyzed_intervals": gaps,
            "analyzed_segments": analyzed,
            "limitation": None if full else "Captured page is not fully attributed to analyzed images; do not claim full-page visual research."}


def _normalize_interaction_analysis(raw: dict) -> dict:
    changed = bool(raw.get("changed", False))
    effect = str(raw.get("effect") or "").strip()
    elements_changed = str(raw.get("elements_changed") or "").strip()
    animation_type = str(raw.get("animation_type") or "unknown").strip().lower()
    confidence = str(raw.get("confidence") or "low").strip().lower()
    evidence = str(raw.get("evidence") or "").strip()

    if animation_type not in ALLOWED_ANIMATION_TYPES:
        animation_type = "unknown"
    if confidence not in {"high", "medium", "low"}:
        confidence = "low"
    if not changed:
        if not effect:
            effect = "No obvious visual change detected"
        if animation_type not in {"none", "unknown"}:
            animation_type = "none"
    if not evidence:
        evidence = (
            "not detected"
            if not changed
            else "Visible difference between before and after frames."
        )

    return {
        "changed": changed,
        "effect": effect,
        "elements_changed": elements_changed or "not detected",
        "animation_type": animation_type,
        "confidence": confidence,
        "evidence": evidence,
    }


def analyze_visual(screenshot_path: str) -> dict:
    """Analyze a local PNG screenshot with DeepSeek vision. Never raises."""
    display_path = (screenshot_path or "").strip()
    path = _resolve_path(display_path)
    if path is None:
        return _fail(display_path, "Empty screenshot_path.")
    if not path.is_file():
        return _fail(display_path, f"Screenshot file not found: {display_path}")

    api_key = _api_key()
    if not api_key:
        return _fail(
            display_path,
            "Missing DEEPSEEK_API_KEY. Put a real key in .env then run again.",
        )

    preprocessing = None
    try:
        inputs, capture = _visual_inputs(display_path, path)
        content = [{"type": "text", "text": (
            "Analyze the visible design across ALL supplied page images. Each image is an "
            "independent viewport capture; sticky navigation may repeat. Return JSON with "
            "style, layout, typography, color, spacing, imagery, visual_effects (global synthesis), "
            "and segment_observations: [{segment_id, observation}]. Ground each local observation "
            "in its labeled image; do not infer unseen page regions."
        )}]
        preprocessings = []
        for item in inputs:
            data_url, prep = _prepare_visual_input(item["path"])
            preprocessings.append(prep)
            content.extend([
                {"type": "text", "text": f"{item['segment_id']} page_interval={item['page_interval']} path={item['screenshot_path']}"},
                {"type": "image_url", "image_url": {"url": data_url, "detail": "high"}},
            ])
        preprocessing = {"strategy": "multi_segment" if len(inputs) > 1 else preprocessings[0]["strategy"],
                         "images_submitted": len(inputs), "inputs": preprocessings}
        client = OpenAI(api_key=api_key, base_url=_base_url())
        response = client.chat.completions.create(
            model=_model(),
            temperature=0,
            max_tokens=MAX_VISUAL_OUTPUT_TOKENS,
            response_format={"type": "json_object"},
            messages=[
                {"role": "system", "content": VISION_SYSTEM},
                {"role": "user", "content": content},
            ],
            extra_body={"thinking": {"type": "disabled"}},
        )
        raw_text = response.choices[0].message.content or "{}"
        parsed = json.loads(raw_text)
        if not isinstance(parsed, dict):
            return _fail(display_path, "Vision model returned non-object JSON.")

        observations = parsed.get("segment_observations")
        if not isinstance(observations, list):
            observations = []
        visual_evidence = _visual_evidence(inputs, capture, observations, preprocessings)
        result = {
            "ok": True,
            "screenshot_path": display_path,
            "analysis": _normalize_analysis(parsed),
            "error": None,
            "input_preprocessing": preprocessing,
            "visual_evidence": visual_evidence,
        }
        artifact_paths = evidence_paths(str(path))
        if artifact_paths and capture:
            artifact = {"source_screenshot_path": display_path,
                        "analysis": result["analysis"], "visual_evidence": visual_evidence}
            artifact_paths[1].write_text(json.dumps(artifact, ensure_ascii=False, indent=2), encoding="utf-8")
            result["visual_evidence_path"] = f"screenshots/{artifact_paths[1].name}"
        return result
    except Exception as exc:
        failed = _fail(display_path, f"{type(exc).__name__}: {exc}")
        if preprocessing is not None:
            failed["input_preprocessing"] = preprocessing
        return failed


def analyze_interaction(
    before_path: str,
    after_path: str,
    interaction_type: str = "hover",
) -> dict:
    """Compare before/after interaction screenshots. Never raises."""
    before_display = (before_path or "").strip()
    after_display = (after_path or "").strip()
    itype = (interaction_type or "unknown").strip().lower() or "unknown"

    before = _resolve_path(before_display)
    after = _resolve_path(after_display)
    if before is None or after is None:
        return {
            "ok": False,
            "interaction_type": itype,
            "before_path": before_display,
            "after_path": after_display,
            "analysis": None,
            "error": "Empty before_path or after_path.",
        }
    if not before.is_file() or not after.is_file():
        return {
            "ok": False,
            "interaction_type": itype,
            "before_path": before_display,
            "after_path": after_display,
            "analysis": None,
            "error": "Before/after screenshot file not found.",
        }

    api_key = _api_key()
    if not api_key:
        return {
            "ok": False,
            "interaction_type": itype,
            "before_path": before_display,
            "after_path": after_display,
            "analysis": None,
            "error": "Missing DEEPSEEK_API_KEY. Put a real key in .env then run again.",
        }

    try:
        client = OpenAI(api_key=api_key, base_url=_base_url())
        response = client.chat.completions.create(
            model=_model(),
            temperature=0,
            response_format={"type": "json_object"},
            messages=[
                {"role": "system", "content": INTERACTION_VISION_SYSTEM},
                {
                    "role": "user",
                    "content": [
                        {
                            "type": "text",
                            "text": (
                                f"Interaction type: {itype}. "
                                "Image 1 is BEFORE. Image 2 is AFTER. "
                                "Compare only visible differences. "
                                "Return JSON with changed, effect, elements_changed, "
                                "animation_type, confidence, evidence."
                            ),
                        },
                        {
                            "type": "image_url",
                            "image_url": {
                                "url": _to_data_url(before),
                                "detail": "high",
                            },
                        },
                        {
                            "type": "image_url",
                            "image_url": {
                                "url": _to_data_url(after),
                                "detail": "high",
                            },
                        },
                    ],
                },
            ],
            extra_body={"thinking": {"type": "disabled"}},
        )
        raw_text = response.choices[0].message.content or "{}"
        parsed = json.loads(raw_text)
        if not isinstance(parsed, dict):
            return {
                "ok": False,
                "interaction_type": itype,
                "before_path": before_display,
                "after_path": after_display,
                "analysis": None,
                "error": "Vision model returned non-object JSON.",
            }

        return {
            "ok": True,
            "interaction_type": itype,
            "before_path": before_display,
            "after_path": after_display,
            "analysis": _normalize_interaction_analysis(parsed),
            "error": None,
        }
    except Exception as exc:
        return {
            "ok": False,
            "interaction_type": itype,
            "before_path": before_display,
            "after_path": after_display,
            "analysis": None,
            "error": f"{type(exc).__name__}: {exc}",
        }


def analyze_screenshot(image_path: str) -> dict:
    return analyze_visual(image_path)
