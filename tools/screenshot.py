"""Screenshot tool — capture a full-page PNG with Playwright."""

from __future__ import annotations

import hashlib
import json
import secrets
from datetime import datetime, timezone
from pathlib import Path

from playwright.sync_api import sync_playwright
from PIL import Image

from tools.page_settle import settle_page
from tools.url_safety import assert_final_page_url, install_navigation_guard, validate_public_url

PROJECT_ROOT = Path(__file__).resolve().parent.parent
SCREENSHOTS_DIR = PROJECT_ROOT / "screenshots"
GOTO_TIMEOUT_MS = 15_000
MAX_SCROLL_SAMPLES = 40
MAX_SCROLL_HEIGHT_PX = 30_000
SCROLL_WAIT_MS = 350
BLANK_INK_RATIO = 0.001
CONTENT_INK_RATIO = 0.006
VISUAL_FULL_PAGE_LIMIT_PX = 4096  # Keep in sync with tools.vision crop threshold.


def _unique_filename(url: str) -> str:
    stamp = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S_%f")
    digest = hashlib.sha1(url.encode("utf-8")).hexdigest()[:8]
    return f"screenshot_{stamp}_{digest}_{secrets.token_hex(4)}.png"


def _ink_ratio(image: Image.Image) -> float:
    """Approximate visible paint relative to the segment background."""
    rgb = image.convert("RGB")
    rgb.thumbnail((240, 180))
    background = rgb.getpixel((0, 0))
    pixels = rgb.tobytes()
    if not pixels:
        return 0.0
    painted = sum(
        1 for offset in range(0, len(pixels), 3)
        if max(abs(pixels[offset + channel] - background[channel]) for channel in range(3)) > 24
    )
    return round(painted / (len(pixels) // 3), 5)


def _segment_content_ratio(image: Image.Image) -> float:
    """Exclude the top fixed navigation when assessing viewport content."""
    top = min(max(0, image.height // 8), 120)
    return _ink_ratio(image.crop((0, top, image.width, image.height)))


def _blank_bands(path: Path, viewport_height: int) -> list[int]:
    with Image.open(path) as image:
        return [
            index for index, top in enumerate(range(0, image.height, viewport_height))
            if _ink_ratio(image.crop((0, top, image.width, min(top + viewport_height, image.height))))
            < BLANK_INK_RATIO
        ]


def _page_dimensions(page) -> dict:
    return page.evaluate("""() => ({
      height: Math.max(document.documentElement.scrollHeight, document.body?.scrollHeight || 0),
      viewport_height: window.innerHeight,
      scroll_y: window.scrollY,
      body_text_chars: (document.body?.innerText || '').trim().length
    })""")


def _visible_dom(page) -> dict:
    return page.evaluate("""() => {
      let textChars = 0, media = 0, visible = 0;
      const nodes = Array.from(document.querySelectorAll('body *')).slice(0, 2500);
      for (const el of nodes) {
        const r = el.getBoundingClientRect();
        if (r.bottom <= 0 || r.top >= innerHeight || r.right <= 0 || r.left >= innerWidth) continue;
        const style = getComputedStyle(el);
        if (style.display === 'none' || style.visibility === 'hidden' || Number(style.opacity) < 0.01) continue;
        visible++;
        if (!el.children.length) textChars += (el.textContent || '').trim().length;
        if (['IMG','VIDEO','CANVAS','SVG'].includes(el.tagName)) media++;
      }
      return {visible_elements: visible, visible_text_chars: textChars, visible_media: media};
    }""")


def _coverage_status(segments: list[dict], blank_bands: list[int],
                     height_before: int, height_after: int, last_y: int,
                     viewport_height: int) -> str:
    if height_after > height_before + viewport_height or last_y + viewport_height < height_after - 100:
        return "partial_height_not_scanned"
    if len(blank_bands) >= 2:
        return "partial_full_page_blank_regions"
    blank_segments = sum(
        1 for segment in segments
        if segment["ink_ratio"] < BLANK_INK_RATIO
        and segment["visible_text_chars"] < 10
        and segment["visible_media"] == 0
    )
    if blank_segments >= 2:
        return "partial_blank_segments"
    return "sampled_no_blank_detected"


def _capture_mismatch_bands(segments: list[dict], blank_bands: list[int],
                            viewport_height: int) -> list[int]:
    """Find blank full-page bands where a viewport capture shows painted content."""
    return sorted({
        band for band in blank_bands
        if any(
            min(segment["actual_y"] + viewport_height, (band + 1) * viewport_height)
            - max(segment["actual_y"], band * viewport_height) >= viewport_height / 2
            and segment["ink_ratio"] >= 0.01
            and (segment["visible_text_chars"] >= 10 or segment["visible_media"] > 0)
            for segment in segments
        )
    })


def _capture_with_coverage(page, abs_path: Path, rel_path: str) -> dict:
    """Rescan growing pages and retain independent, overlapping viewport evidence."""
    before = _page_dimensions(page)
    viewport = max(1, int(before["viewport_height"]))
    height_before = max(viewport, int(before["height"]))
    step = max(1, int(viewport * 0.8))
    segments: list[dict] = []
    y = 0
    stable_bottom_checks = 0
    for index in range(MAX_SCROLL_SAMPLES):
        page.evaluate("(y) => window.scrollTo({top: y, behavior: 'instant'})", y)
        page.wait_for_timeout(SCROLL_WAIT_MS)
        dom = _visible_dom(page)
        dimensions = _page_dimensions(page)
        actual_y = int(dimensions["scroll_y"])
        current_height = max(viewport, int(dimensions["height"]))
        bottom_y = max(0, min(current_height, MAX_SCROLL_HEIGHT_PX) - viewport)
        if (segments and actual_y == int(segments[-1]["actual_y"])
                and current_height == int(segments[-1]["document_height_at_capture"])):
            if actual_y >= bottom_y - 2:
                stable_bottom_checks += 1
                if stable_bottom_checks >= 2:
                    break
                page.wait_for_timeout(SCROLL_WAIT_MS)
                y = bottom_y
                continue
            break  # Scroll lock before the bottom; report the unscanned range.
        segment_path = abs_path.with_name(f"{abs_path.stem}_segment_{index:02d}.png")
        page.screenshot(path=str(segment_path), full_page=False)
        with Image.open(segment_path) as segment_image:
            ink = _ink_ratio(segment_image)
            content_ink = _segment_content_ratio(segment_image)
            image_size = [segment_image.width, segment_image.height]
        has_dom_content = int(dom["visible_text_chars"]) >= 10 or int(dom["visible_media"]) > 0
        has_visual_content = (
            content_ink >= CONTENT_INK_RATIO
            or int(dom["visible_text_chars"]) >= 30
            or int(dom["visible_media"]) > 0
        )
        valid = (
            image_size[0] > 0 and image_size[1] > 0
            and segment_path.stat().st_size > 500
            and has_dom_content and has_visual_content
        )
        segments.append({
            "segment_id": f"segment_{index:02d}",
            "requested_y": y,
            "actual_y": actual_y,
            "scanned_interval": [actual_y, min(actual_y + viewport, int(dimensions["height"]))],
            "document_height_at_capture": int(dimensions["height"]),
            "visible_text_chars": int(dom["visible_text_chars"]),
            "visible_media": int(dom["visible_media"]),
            "visible_elements": int(dom["visible_elements"]),
            "ink_ratio": ink,
            "content_ink_ratio": content_ink,
            "content_reason": (
                "paint" if content_ink >= CONTENT_INK_RATIO
                else "text" if int(dom["visible_text_chars"]) >= 30
                else "media" if int(dom["visible_media"]) > 0
                else "unverified"
            ),
            "image_size": image_size,
            "image_bytes": segment_path.stat().st_size,
            "content_status": "complete" if valid else "unverified_blank_or_empty",
            "screenshot_path": f"screenshots/{segment_path.name}",
        })
        observed = _page_dimensions(page)
        current_height = max(viewport, int(observed["height"]))
        bottom_y = max(0, min(current_height, MAX_SCROLL_HEIGHT_PX) - viewport)
        if actual_y >= bottom_y - 2:
            page.wait_for_timeout(SCROLL_WAIT_MS)
            settled = _page_dimensions(page)
            if int(settled["height"]) <= current_height and int(settled["scroll_y"]) >= bottom_y - 2:
                stable_bottom_checks += 1
            else:
                stable_bottom_checks = 0
            if stable_bottom_checks >= 2:
                break
        else:
            stable_bottom_checks = 0
        next_y = min(actual_y + step, bottom_y)
        if next_y <= actual_y and current_height > viewport:
            break  # Scroll lock or an unreachable bottom; report the gap below.
        y = next_y
    after = _page_dimensions(page)
    final_height = max(viewport, int(after["height"]))
    intervals = sorted((s["scanned_interval"] for s in segments), key=lambda item: item[0])
    merged: list[list[int]] = []
    for start, end in intervals:
        if merged and start <= merged[-1][1]:
            merged[-1][1] = max(merged[-1][1], end)
        else:
            merged.append([start, end])
    unscanned: list[list[int]] = []
    cursor = 0
    for start, end in merged:
        if start > cursor:
            unscanned.append([cursor, start])
        cursor = max(cursor, end)
    if cursor < final_height:
        unscanned.append([cursor, final_height])
    page.evaluate("() => window.scrollTo({top: 0, behavior: 'instant'})")
    page.wait_for_timeout(SCROLL_WAIT_MS)
    page.screenshot(path=str(abs_path), full_page=True)
    blank_bands = _blank_bands(abs_path, viewport)
    mismatch_bands = _capture_mismatch_bands(segments, blank_bands, viewport)
    valid_paths = [s["screenshot_path"] for s in segments if s["content_status"] == "complete"]
    full_page_usable = not blank_bands and not mismatch_bands and final_height <= VISUAL_FULL_PAGE_LIMIT_PX
    preferred_path = rel_path if full_page_usable else (valid_paths[0] if valid_paths else None)
    if unscanned:
        status = "partial_height_not_scanned"
    elif len(valid_paths) != len(segments):
        status = "partial_empty_segments"
    elif mismatch_bands or blank_bands:
        status = "segments_complete_full_page_unreliable"
    else:
        status = "segments_complete"
    coverage = {
        "status": status,
        "document_height_before": height_before,
        "document_height_after": final_height,
        "final_page_height": final_height,
        "viewport_height": viewport,
        "body_text_chars_before": int(before["body_text_chars"]),
        "body_text_chars_after": int(after["body_text_chars"]),
        "segment_count": len(segments),
        "valid_segment_count": len(valid_paths),
        "scanned_intervals": merged,
        "unscanned_intervals": unscanned,
        "preferred_visual_input_path": preferred_path,
        "visual_input_paths": valid_paths if not full_page_usable else [rel_path],
        "visual_input_scope": "full_page" if full_page_usable else "individual_segments_not_stitched",
        "full_page_blank_band_indices": blank_bands,
        "full_page_capture_mismatch_band_indices": mismatch_bands,
        "segments": segments,
        "limitation": (
            "Viewport sampling does not prove all dynamic content loaded. "
            + ("Some viewport segments contain content absent from the full-page screenshot. "
               if mismatch_bands else "")
            + "Segments are not stitched, so fixed/sticky elements are not duplicated in a composite. "
            "A single segment analysis does not establish full-page visual coverage."
        ),
    }
    metadata_path = abs_path.with_suffix(".coverage.json")
    metadata_path.write_text(json.dumps(coverage, ensure_ascii=False, indent=2), encoding="utf-8")
    return {"status": status, "segment_count": len(segments),
            "valid_segment_count": len(valid_paths),
            "final_page_height": final_height,
            "unscanned_intervals": unscanned,
            "visual_input_paths": coverage["visual_input_paths"],
            "preferred_visual_input_path": preferred_path,
            "visual_input_scope": coverage["visual_input_scope"],
            "full_page_blank_band_count": len(blank_bands),
            "full_page_capture_mismatch_band_count": len(mismatch_bands),
            "metadata_path": f"screenshots/{metadata_path.name}",
            "segments": [
                {"segment_id": s["segment_id"], "screenshot_path": s["screenshot_path"],
                 "page_interval": s["scanned_interval"], "content_status": s["content_status"]}
                for s in segments
            ],
            "limitation": coverage["limitation"]}


def screenshot(url: str) -> dict:
    """
    Open a URL and save a full-page screenshot under screenshots/.

    Never raises to the Agent Loop: failures become ok=False + error.
    """
    if not (url or "").strip():
        return {
            "ok": False,
            "url": url or "",
            "title": "",
            "screenshot_path": None,
            "error": "Empty URL.",
        }

    try:
        url = validate_public_url(url, resolve_dns=True)
    except ValueError as exc:
        return {"ok": False, "url": "", "title": "", "screenshot_path": None,
                "error": f"Unsafe URL: {exc}"}
    playwright = None
    browser = None

    try:
        SCREENSHOTS_DIR.mkdir(parents=True, exist_ok=True)
        filename = _unique_filename(url)
        abs_path = SCREENSHOTS_DIR / filename
        rel_path = f"screenshots/{filename}"

        playwright = sync_playwright().start()
        browser = playwright.chromium.launch(headless=True)
        page = browser.new_page(viewport={"width": 1440, "height": 900})
        install_navigation_guard(page)
        page.goto(url, wait_until="domcontentloaded", timeout=GOTO_TIMEOUT_MS)
        final_url = assert_final_page_url(page)
        settle_page(page)

        title = page.title() or ""
        coverage = _capture_with_coverage(page, abs_path, rel_path)

        if not abs_path.is_file() or abs_path.stat().st_size <= 0:
            return {
                "ok": False,
                "url": url,
                "title": title,
                "screenshot_path": None,
                "error": "Screenshot file was not written.",
            }

        return {
            "ok": bool(coverage["preferred_visual_input_path"]),
            "url": final_url,
            "title": title,
            "screenshot_path": coverage["preferred_visual_input_path"],
            "full_page_screenshot_path": rel_path,
            "coverage": coverage,
            "error": None if coverage["preferred_visual_input_path"] else "No valid screenshot segment was captured.",
        }
    except Exception as exc:
        return {
            "ok": False,
            "url": url,
            "title": "",
            "screenshot_path": None,
            "error": f"{type(exc).__name__}: {exc}",
        }
    finally:
        if browser is not None:
            try:
                browser.close()
            except Exception:
                pass
        if playwright is not None:
            try:
                playwright.stop()
            except Exception:
                pass
