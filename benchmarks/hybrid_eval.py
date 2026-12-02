"""Score LLM pre-label layers plus local edge refinement against dev gold (diagnostic).

For every dev case whose catalog item carries the given pre-label layer, score the
raw layer boxes and several ``box_refine`` variants with the harness metrics, so
refinement ideas can be compared without re-running the LLM.

    uv run python -m benchmarks.hybrid_eval --layer haiku_ov [--per-scan]
"""

from __future__ import annotations

import argparse
import json
import os
import statistics
from concurrent.futures import ProcessPoolExecutor

from PIL import Image

from benchmarks.hillclimb import manifest as mf
from scansplitter.benchmark_metrics import score_rectangles
from scansplitter.box_refine import RefineConfig, refine_rects
from scansplitter.datasets.catalog import get_catalog

VARIANTS = {
    "raw": None,
    "snap": RefineConfig(snap=True, tighten=False),
    "tighten": RefineConfig(snap=False, tighten=True),
    "snap+tighten": RefineConfig(snap=True, tighten=True),
    "sam+snap+tighten": RefineConfig(sam=True, snap=True, tighten=True),
    "snap+tighten+ghost": RefineConfig(snap=True, tighten=True, drop_ghosts=True),
}


def _r(row):
    return ((row[0], row[1]), (row[2], row[3]), row[4])


def layer_cases(layer: str) -> list[dict]:
    cat = get_catalog()
    by_path = {}
    for item_id in cat.item_ids(sort="id", limit=1_000_000):
        item = cat.get_item(item_id)
        # "a,b": layer b overrides layer a where both exist (e.g. partial reruns)
        for name in layer.split(","):
            entry = (item.get("prelabels") or {}).get(name)
            if entry is not None:
                by_path[os.path.normpath(str(cat.item_path(item)))] = entry["rects"]
    out = []
    for case in mf.cases_for_tier(mf.load(), "dev"):
        rects = by_path.get(os.path.normpath(case["image"]))
        if rects is not None:
            out.append({**case, "rough": rects})
    return out


def _score_case(args: tuple[dict, list[str]]) -> dict:
    case, names = args
    Image.MAX_IMAGE_PIXELS = None
    gold = [_r(r) for r in case["rectangles"]]
    rough = [_r(r) for r in case["rough"]]
    with Image.open(case["image"]) as handle:
        image = handle.convert("RGB")
    res = {"id": case["id"], "group": case["group"], "n_gold": len(gold), "n_rough": len(rough)}
    for name in names:
        cfg = VARIANTS[name]
        rects = rough if cfg is None else refine_rects(image, rough, cfg)
        res[name] = score_rectangles(gold, rects)["box_quality"]
    return res


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--layer", required=True)
    ap.add_argument("--variants", default=",".join(VARIANTS))
    ap.add_argument("--workers", type=int, default=8)
    ap.add_argument("--per-scan", action="store_true")
    ap.add_argument("--baseline", help="harness --per-scan JSON (e.g. v7) to compare on the same scans")
    a = ap.parse_args()
    names = a.variants.split(",")
    cases = layer_cases(a.layer)
    if not cases:
        raise SystemExit(f"no dev cases carry layer {a.layer!r}")
    with ProcessPoolExecutor(a.workers) as pool:
        rows = list(pool.map(_score_case, [(c, names) for c in cases]))
    base = {}
    if a.baseline:
        base = {r["id"]: r["box_quality"] for r in json.load(open(a.baseline))["rows"]}
    if a.per_scan:
        for r in rows:
            cells = "  ".join(f"{r[n]:.3f}" for n in names)
            b = f"  v7={base[r['id']]:.3f}" if r["id"] in base else ""
            print(f"{r['id'][:22]:22} gold={r['n_gold']:2} llm={r['n_rough']:2}  {cells}{b}")
    print(f"scans={len(rows)} layer={a.layer}  mean box quality:")
    if base:
        print(f"  {'v7':18} {statistics.mean(base[r['id']] for r in rows):.4f}")
    for n in names:
        print(f"  {n:18} {statistics.mean(r[n] for r in rows):.4f}")


if __name__ == "__main__":
    main()
