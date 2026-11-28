"""Local screenshot/vision evidence handoff; no database or model calls."""

from __future__ import annotations

import json
import re
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent
_SEGMENT_SUFFIX = re.compile(r"_segment_\d+$")


def evidence_paths(image_path: str) -> tuple[Path, Path] | None:
    """Only accept captures inside this project's screenshots directory."""
    path = Path(str(image_path or ""))
    if not path.is_absolute():
        path = PROJECT_ROOT / path
    path = path.resolve()
    if not path.is_relative_to((PROJECT_ROOT / "screenshots").resolve()):
        return None
    stem = _SEGMENT_SUFFIX.sub("", path.stem)
    return path.with_name(stem + ".coverage.json"), path.with_name(stem + ".visual-analysis.json")


def read_capture_coverage(image_path: str) -> dict | None:
    paths = evidence_paths(image_path)
    if not paths or not paths[0].is_file():
        return None
    try:
        data = json.loads(paths[0].read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else None
    except (OSError, ValueError):
        return None


def read_visual_artifact(image_path: str) -> dict | None:
    paths = evidence_paths(image_path)
    if not paths or not paths[1].is_file():
        return None
    try:
        data = json.loads(paths[1].read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else None
    except (OSError, ValueError):
        return None
