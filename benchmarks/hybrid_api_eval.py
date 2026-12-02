"""Measure the scripted llm-hybrid detector on dev scans: quality, tokens, cost, latency.

Paid: every uncached scan is one vision request. Responses are cached (llm-cache), so a
re-run is free. Dev tier only; use the hill-climb ``gate`` command for the gate tier.

    OPENROUTER_API_KEY=... uv run python -m benchmarks.hybrid_api_eval --limit 40 [--effort low]
"""

from __future__ import annotations

import argparse
import random
import statistics
from concurrent.futures import ThreadPoolExecutor

import cv2
import numpy as np
from PIL import Image

from benchmarks.hillclimb import manifest as mf
from scansplitter.benchmark_metrics import score_rectangles
from scansplitter.box_refine import RefineConfig, refine_rects
from scansplitter.llm_hybrid import HybridConfig, HybridDetectionError, ask_model


def _r(row):
    return ((row[0], row[1]), (row[2], row[3]), row[4])


def run_case(case: dict, cfg: HybridConfig) -> dict:
    Image.MAX_IMAGE_PIXELS = None
    with Image.open(case["image"]) as handle:
        image = handle.convert("RGB")
    try:
        answer = ask_model(image, cfg)
    except HybridDetectionError as exc:
        return {"id": case["id"], "error": str(exc)}
    rough = [cv2.minAreaRect(np.asarray(q, dtype=np.float32)) for q in answer["quads"]]
    refined = refine_rects(image, rough, RefineConfig()) if rough else []
    gold = [_r(r) for r in case["rectangles"]]
    return {
        "id": case["id"], "group": case["group"], "n_gold": len(gold), "n_llm": len(rough),
        "raw": score_rectangles(gold, rough)["box_quality"],
        "refined": score_rectangles(gold, refined)["box_quality"],
        "usage": answer.get("usage") or {}, "seconds": answer.get("seconds"), "cached": answer["cached"],
    }


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--limit", type=int, default=40)
    ap.add_argument("--seed", type=int, default=7)
    ap.add_argument("--offset", type=int, default=0)
    ap.add_argument("--provider", default="")
    ap.add_argument("--model", default="")
    ap.add_argument("--effort", default="medium")
    ap.add_argument("--no-check", dest="check", action="store_false", help="skip the review call")
    ap.add_argument("--threads", type=int, default=4)
    ap.add_argument("--per-scan", action="store_true")
    a = ap.parse_args()
    cases = mf.cases_for_tier(mf.load(), "dev")
    random.Random(a.seed).shuffle(cases)
    cases = cases[a.offset : a.offset + a.limit]
    cfg = HybridConfig(provider=a.provider, model=a.model, effort=a.effort, check=a.check)
    with ThreadPoolExecutor(a.threads) as pool:
        rows = list(pool.map(lambda c: run_case(c, cfg), cases))
    ok = [r for r in rows if "error" not in r]
    for r in rows:
        if "error" in r:
            print(f"ERROR {r['id']}: {r['error']}")
        elif a.per_scan:
            print(f"{r['id'][:24]:24} gold={r['n_gold']:2} llm={r['n_llm']:2} raw={r['raw']:.3f} "
                  f"refined={r['refined']:.3f} in={r['usage'].get('input_tokens')} "
                  f"out={r['usage'].get('output_tokens')} {r['seconds'] or 0:.1f}s")
    if not ok:
        return
    tin = [r["usage"].get("input_tokens") or 0 for r in ok]
    tout = [r["usage"].get("output_tokens") or 0 for r in ok]
    costs = [r["usage"].get("cost") for r in ok if r["usage"].get("cost") is not None]
    secs = [r["seconds"] for r in ok if r["seconds"]]
    print(f"scans={len(ok)} errors={len(rows) - len(ok)} effort={a.effort} check={a.check}")
    print(f"  box quality raw {statistics.mean(r['raw'] for r in ok):.4f}  "
          f"refined {statistics.mean(r['refined'] for r in ok):.4f}  "
          f"count ok {sum(r['n_gold'] == r['n_llm'] for r in ok)}/{len(ok)}")
    print(f"  tokens/scan in {statistics.mean(tin):.0f} out {statistics.mean(tout):.0f}")
    if costs:
        print(f"  cost/scan ${statistics.mean(costs):.5f} (total ${sum(costs):.4f}, OpenRouter-reported)")
    if secs:
        print(f"  latency median {statistics.median(secs):.1f}s max {max(secs):.1f}s")


if __name__ == "__main__":
    main()
