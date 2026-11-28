"""Isolated DeepSeek vision experiment for the preserved Linear screenshot."""

from __future__ import annotations

import json
import sys
import time
from datetime import datetime
from pathlib import Path

from PIL import Image

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from tools.vision import analyze_visual

SOURCE = ROOT / "screenshots" / "screenshot_20261106_132314_c2efa106.png"
OUT_DIR = ROOT / "reports" / "diagnostics" / "linear_vision"


def image_meta(path: Path) -> dict:
    with Image.open(path) as image:
        return {
            "path": str(path.relative_to(ROOT)).replace("\\", "/"),
            "width": image.width,
            "height": image.height,
            "mode": image.mode,
            "bytes": path.stat().st_size,
        }


def run_case(name: str, path: Path) -> dict:
    started = time.perf_counter()
    result = analyze_visual(str(path))
    elapsed = time.perf_counter() - started
    return {
        "name": name,
        **image_meta(path),
        "elapsed_seconds": round(elapsed, 3),
        "api_result": result,
    }


def main() -> None:
    if not SOURCE.is_file():
        raise FileNotFoundError(SOURCE)
    OUT_DIR.mkdir(parents=True, exist_ok=True)

    crop_path = OUT_DIR / "linear_top_1440x2048.png"
    scaled_path = OUT_DIR / "linear_full_scaled_592x4096.png"
    with Image.open(SOURCE) as image:
        image.crop((0, 0, image.width, min(2048, image.height))).save(crop_path)
        scale = min(1.0, 4096 / image.height)
        size = (max(1, round(image.width * scale)), max(1, round(image.height * scale)))
        image.resize(size, Image.Resampling.LANCZOS).save(scaled_path, optimize=True)

    payload = {
        "experiment": "baseline_v0_1_linear_vision_isolation",
        "created_at": datetime.now().astimezone().isoformat(timespec="seconds"),
        "source_preserved": True,
        "cases": [
            run_case("original", SOURCE),
            run_case("top_crop", crop_path),
            run_case("full_proportional_downscale", scaled_path),
        ],
    }
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    out = OUT_DIR / f"linear_vision_isolation_{stamp}.json"
    out.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(payload, ensure_ascii=False, indent=2))
    print("RESULT_PATH", out)


if __name__ == "__main__":
    main()
