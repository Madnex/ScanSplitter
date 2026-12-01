"""Proposal-recall diagnostic for v7 on the hill-climb dev tier (diagnostic only, not a judge).

For every ground-truth print it records the best IoU reached by the final v7 output and by
each internal proposal stream (v5 anchors, v3, capped v3, chroma) before arbitration, plus
the print's area as a fraction of the page. This tells whether a missed print was never
proposed, proposed but dropped by selection/ghost rejection, or below the area floor.

    uv run python -m benchmarks.diagnose_recall --out recall.json [--workers 8]
"""

from __future__ import annotations

import argparse
import json
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

from PIL import Image

from benchmarks.hillclimb import manifest as mf
from scansplitter import detector_v7 as v7
from scansplitter.benchmark_metrics import rotated_iou


def _rect(row) -> tuple:
    cx, cy, w, h, a = row
    return ((cx, cy), (w, h), a)


def _diagnose(case: dict) -> dict:
    Image.MAX_IMAGE_PIXELS = None
    captured: dict[str, list] = {}
    orig_select = v7._select

    def spy_select(anchors, alternatives, cfg=v7.DEFAULT_CONFIG):
        captured["anchors"] = [a["rect"] for a in anchors]
        captured["alternatives"] = [a["rect"] for a in alternatives]
        out = orig_select(anchors, alternatives, cfg)
        captured["selected"] = [a["rect"] for a in out]
        return out

    v7._select = spy_select
    try:
        with Image.open(case["image"]) as handle:
            image = handle.convert("RGB")
        # floor 0 so proposals below the shipped 2% floor are visible too
        final = v7.detect_photos_v7(image)
        captured_default = dict(captured)
        captured.clear()
        v7.detect_photos_v7(image, min_area_ratio=0.0005)
        captured_low = dict(captured)
    finally:
        v7._select = orig_select
    width, height = image.size
    page = width * height
    final_rects = [(r.center, r.size, r.angle) for r in final]

    def best(rects, gt):
        return max((rotated_iou(gt, r) for r in rects), default=0.0)

    prints = []
    for row in case["rectangles"]:
        gt = _rect(row)
        prints.append({
            "area_ratio": row[2] * row[3] / page,
            "final": best(final_rects, gt),
            "anchors": best(captured_default.get("anchors", []), gt),
            "alternatives": best(captured_default.get("alternatives", []), gt),
            "selected": best(captured_default.get("selected", []), gt),
            "low_floor_any": best(
                captured_low.get("anchors", []) + captured_low.get("alternatives", []), gt),
        })
    return {"id": case["id"], "group": case["group"], "size": [width, height], "prints": prints,
            "n_final": len(final_rects)}


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--out", required=True)
    parser.add_argument("--workers", type=int, default=8)
    args = parser.parse_args()
    cases = mf.cases_for_tier(mf.load(), "dev")
    with ProcessPoolExecutor(args.workers) as pool:
        rows = list(pool.map(_diagnose, cases))
    Path(args.out).write_text(json.dumps(rows, indent=1))
    print(f"wrote {len(rows)} scans to {args.out}")


if __name__ == "__main__":
    main()
