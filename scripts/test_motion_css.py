"""Motion CSS extraction — in-use keyframes/transitions only, with caps."""

from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from playwright.sync_api import sync_playwright

from tools.frontend import (
    MAX_KEYFRAMES,
    cap_motion_css,
    extract_motion_css_from_page,
    merge_motion_css_into_case,
)
from agent.prompts import _compact_result
from tools.memory import _normalize_case
from tools.vision import INTERACTION_VISION_SYSTEM

FIXTURE = """<!DOCTYPE html>
<html>
<head>
<style>
@keyframes unusedSpin {
  from { transform: rotate(0deg); }
  to { transform: rotate(360deg); }
}
@keyframes fadeIn {
  from { opacity: 0; }
  to { opacity: 1; }
}
.hero { animation: fadeIn 1s ease both; }
button.cta {
  transition: transform 0.3s ease;
}
button.cta:hover {
  transform: scale(1.05);
}
button.cta:focus {
  outline-color: blue;
  transition: outline-color 0.15s;
}
a.plain:hover { color: red; }
</style>
</head>
<body>
  <div class="hero">Hello</div>
  <button class="cta">Go</button>
  <a class="plain" href="/">link</a>
</body>
</html>
"""


def _extract_fixture() -> dict:
    playwright = sync_playwright().start()
    browser = playwright.chromium.launch(headless=True)
    try:
        page = browser.new_page()
        page.set_content(FIXTURE, wait_until="domcontentloaded")
        return extract_motion_css_from_page(page)
    finally:
        browser.close()
        playwright.stop()


def test_hover_without_hovering() -> None:
    motion = _extract_fixture()
    blob = "\n".join(
        [str(k.get("css") or "") for k in motion["keyframes"]]
        + [str(t.get("css") or "") for t in motion["transitions"]]
    ).lower()
    assert "fadein" in blob or any(k.get("name") == "fadeIn" for k in motion["keyframes"]), motion
    assert any(
        "hover" in (t.get("triggers") or []) and "cta" in (t.get("selector") or "")
        for t in motion["transitions"]
    ), motion
    assert "unusedspin" not in blob
    assert not any(k.get("name") == "unusedSpin" for k in motion["keyframes"]), motion
    assert "a.plain:hover" not in blob


def test_caps_and_omitted() -> None:
    raw = {
        "keyframes": [
            {"name": f"kf{i}", "css": f"@keyframes kf{i} {{ from {{opacity:0}} to {{opacity:1}} }}", "used_by": ["div"]}
            for i in range(40)
        ],
        "transitions": [
            {"selector": f".b{i}", "css": f".b{i} {{ transition: all 0.2s; }}", "duration": "0.2s", "triggers": ["hover"]}
            for i in range(40)
        ],
        "omitted": ["cross_origin_stylesheet"],
        "unused_keyframe_count": 3,
    }
    capped = cap_motion_css(raw)
    assert len(capped["keyframes"]) <= MAX_KEYFRAMES
    assert "capped" in capped["omitted"]
    assert "cross_origin_stylesheet" in capped["omitted"]
    assert any(str(x).startswith("unused_keyframes:") for x in capped["omitted"])
    assert cap_motion_css(None)["keyframes"] == []
    assert cap_motion_css("nope")["transitions"] == []


def test_merge_uses_cache_not_llm() -> None:
    cached = {
        "https://example.com/x": {
            "keyframes": [{"name": "fadeIn", "css": "@keyframes fadeIn { to { opacity: 1 } }", "used_by": [".hero"]}],
            "transitions": [],
            "omitted": [],
        }
    }
    case = {
        "url": "https://example.com/x/",
        "title": "X",
        "frontend": {"libraries": []},
    }
    merged = merge_motion_css_into_case(case, cached)
    assert merged["frontend"]["motion_css"]["keyframes"][0]["name"] == "fadeIn"
    skipped = merge_motion_css_into_case({"url": "https://other.example/", "frontend": {}}, cached)
    assert "motion_css" not in (skipped.get("frontend") or {})


def test_normalize_case_keeps_motion_css() -> None:
    raw = {
        "title": "Demo",
        "url": "https://example.com/x",
        "visual": {"style": "Minimal"},
        "frontend": {
            "motion_css": {
                "keyframes": [
                    {"name": "fadeIn", "css": "@keyframes fadeIn { to { opacity: 1 } }", "used_by": [".hero"]}
                ],
                "transitions": [],
                "omitted": ["capped"],
            }
        },
    }
    out = _normalize_case(raw, "001", "https://example.com/x")
    assert out["frontend"]["motion_css"]["keyframes"][0]["name"] == "fadeIn"
    empty = _normalize_case(
        {"title": "E", "url": "https://example.com/e", "visual": {"style": "x"}},
        "002",
        "https://example.com/e",
    )
    assert "motion_css" not in empty["frontend"]


def test_compact_frontend_hides_full_css() -> None:
    slim = _compact_result(
        "inspect_frontend",
        {
            "ok": True,
            "motion_css": {
                "keyframes": [{"name": "fadeIn", "css": "@keyframes fadeIn { to { opacity: 1 } }"}],
                "transitions": [{"css": "a { transition: 0.2s }"}],
                "omitted": [],
            },
        },
    )
    assert slim["motion_css"]["keyframe_count"] == 1
    assert "@keyframes" not in str(slim["motion_css"])


def test_vision_prompt_asks_for_process() -> None:
    assert "3-6 sentences" in INTERACTION_VISION_SYSTEM
    assert "Do not quote CSS" in INTERACTION_VISION_SYSTEM
    assert "before" in INTERACTION_VISION_SYSTEM.lower()


def main() -> None:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(errors="replace")
    test_hover_without_hovering()
    test_caps_and_omitted()
    test_merge_uses_cache_not_llm()
    test_normalize_case_keeps_motion_css()
    test_compact_frontend_hides_full_css()
    test_vision_prompt_asks_for_process()
    print("ok")


if __name__ == "__main__":
    main()
