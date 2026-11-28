"""Offline regression test for over-tall screenshot preprocessing."""

from __future__ import annotations

import base64
import io
import sys
from pathlib import Path

from PIL import Image

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from tools.vision import _prepare_visual_input


def main() -> None:
    source = ROOT / "screenshots" / "screenshot_20261106_132314_c2efa106.png"
    before = source.read_bytes()
    data_url, meta = _prepare_visual_input(source)
    after = source.read_bytes()

    assert before == after
    assert meta["strategy"] == "top_crop_preserve_width"
    assert meta["original"]["width"] == 1440
    assert meta["original"]["height"] == 9960
    assert meta["submitted"]["width"] == 1440
    assert meta["submitted"]["height"] == 2048
    assert meta["source_preserved"] is True
    assert meta["visual_coverage_status"] == "partial_top_crop"
    assert meta["unseen_height_px"] == 9960 - 2048

    payload = base64.b64decode(data_url.split(",", 1)[1])
    with Image.open(io.BytesIO(payload)) as image:
        assert image.size == (1440, 2048)
    print("VISION PREPROCESSING TEST PASSED", meta)


if __name__ == "__main__":
    main()
