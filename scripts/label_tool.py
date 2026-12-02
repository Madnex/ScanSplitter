#!/usr/bin/env python3
"""Local helper for hand/agent labeling of dataset items (no network).

    label_tool.py overview <id>                 -> PNG of the whole scan with a coordinate grid
    label_tool.py refine <id> '<quads json>'    -> one zoomed PNG per quad, box drawn in magenta
    label_tool.py save <id> '<quads json>' [--layer claude] [--note TEXT]
                                                -> fit rotated rects, store as a pre-label layer

Quads are [[x,y],[x,y],[x,y],[x,y]] (TL, TR, BR, BL) in ORIGINAL pixel coordinates.
Grid labels in the PNGs are original coordinates. Never touches gold/silver labels.
"""

from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import sys
from pathlib import Path

import cv2
import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
from scansplitter.datasets.catalog import get_catalog  # noqa: E402
from scansplitter.llm_hybrid import render_grid  # noqa: E402

OUT = Path(os.environ.get("LABEL_TOOL_OUT", "/tmp/label_tool"))


def resolve(cat, prefix: str) -> dict:
    import sqlite3
    db = sqlite3.connect(str(cat.root / "catalog.db"))
    rows = db.execute("select id from items where id like ?", (prefix + "%",)).fetchall()
    if len(rows) != 1:
        sys.exit(f"id prefix {prefix!r} matches {len(rows)} items")
    return cat.get_item(rows[0][0])


def render(img, box, quads=(), max_side=1500):
    return render_grid(img, box, quads, max_side)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("cmd", choices=["overview", "refine", "save"])
    ap.add_argument("id")
    ap.add_argument("quads", nargs="?", default="[]")
    ap.add_argument("--layer", default="claude")
    ap.add_argument("--note", default="")
    ap.add_argument("--model", default="claude-opus-5.5 (agent, grid+zoom)")
    ap.add_argument("--margin", type=float, default=0.08)
    a = ap.parse_args()
    cat = get_catalog()
    it = resolve(cat, a.id)
    quads = json.loads(a.quads)
    OUT.mkdir(parents=True, exist_ok=True)
    if a.cmd == "save":
        rects = []
        for q in quads:
            (cx, cy), (w, h), ang = cv2.minAreaRect(np.array(q, np.float32))
            rects.append([round(cx, 1), round(cy, 1), round(w, 1), round(h, 1), round(ang, 2)])
        entry = {"rects": rects, "runtime": None, "model": a.model,
                 "ts": dt.datetime.now(dt.UTC).strftime("%Y-%m-%dT%H:%M:%SZ"), "note": a.note}
        cat.apply_prelabels(it["id"], {a.layer: entry}, it["disagreement"], it["consensus"], None, False)
        print(f"saved {len(rects)} boxes to {it['id'][:8]} layer={a.layer}")
        return
    img = cv2.imread(str(cat.root / it["file"]))
    H, W = img.shape[:2]
    if a.cmd == "overview":
        p = OUT / f"{it['id'][:8]}_overview.png"
        cv2.imwrite(str(p), render(img, (0, 0, W, H), quads))
        print(f"{p}  size={W}x{H}  source={it['source']}  title={it.get('meta', {}).get('title', '')}")
        return
    for k, q in enumerate(quads):
        arr = np.array(q, float)
        m = a.margin * max(np.ptp(arr[:, 0]), np.ptp(arr[:, 1])) + 15
        box = (int(max(0, arr[:, 0].min() - m)), int(max(0, arr[:, 1].min() - m)),
               int(min(W, arr[:, 0].max() + m)), int(min(H, arr[:, 1].max() + m)))
        p = OUT / f"{it['id'][:8]}_q{k}.png"
        cv2.imwrite(str(p), render(img, box, [q], max_side=1100))
        print(f"{p}  crop x {box[0]}..{box[2]} y {box[1]}..{box[3]}")


if __name__ == "__main__":
    main()
