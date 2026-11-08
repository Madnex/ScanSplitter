"""Per-scan scoring and aggregates for the hill-climb harness.

PROTECTED (see integrity.py). Reuses ``scansplitter.benchmark_metrics`` matching and
``benchmarks.evaluate.summarize`` for micro-averaged F1.
"""

from __future__ import annotations

from typing import Any

import numpy as np

from benchmarks.evaluate import as_rect, summarize
from scansplitter.benchmark_metrics import score_rectangles

ZERO_EDIT_IOU = 0.90
ERROR_CLASSES = ("ok", "missed", "extra", "clipped", "shifted", "loose")
GEOMETRY_TOLERANCE = 0.02


def score_scan(
    expected: list[list[float]], actual: list[list[float]]
) -> dict[str, Any]:
    """Score one scan; rectangles are [cx, cy, w, h, angle_degrees]."""
    exp = [as_rect(v) for v in expected]
    act = [as_rect(v) for v in actual]
    raw = score_rectangles(exp, act, 0.5, 0.85)
    ious = list(raw["assigned_ious"])
    zero_edit = bool(raw["count_correct"]) and all(v >= ZERO_EDIT_IOU for v in ious)
    return {
        **raw,
        "zero_edit": zero_edit,
        "error_class": classify(raw, zero_edit),
    }


def classify(raw: dict[str, Any], zero_edit: bool) -> str:
    """One error class per scan (the dominant failure).

    missed: more wanted prints unmatched (IoU < .5) than extra boxes; extra: the
    opposite; shifted: equal non-zero unmatched on both sides (right count, wrong place).
    With every print matched: clipped (coverage clearly below tightness), loose
    (tightness clearly below coverage) or shifted when neither dominates.
    """
    if zero_edit:
        return "ok"
    false_negative, false_positive = raw["false_negative"], raw["false_positive"]
    if false_negative > false_positive:
        return "missed"
    if false_positive > false_negative:
        return "extra"
    if false_negative > 0:
        return "shifted"
    coverage, tightness = raw["content_coverage"], raw["crop_tightness"]
    if coverage < tightness - GEOMETRY_TOLERANCE:
        return "clipped"
    if tightness < coverage - GEOMETRY_TOLERANCE:
        return "loose"
    return "shifted"


def public_row(case: dict[str, Any], scored: dict[str, Any], runtime: float) -> dict[str, Any]:
    """The per-scan row exposed by the evaluator."""
    return {
        "id": case["id"],
        "group": case["group"],
        "expected": scored["expected"],
        "detected": scored["detected"],
        "box_quality": scored["box_quality"],
        "f1_50": scored["f1"],
        "f1_85": scored["strict_f1"],
        "count_correct": bool(scored["count_correct"]),
        "coverage": scored["content_coverage"],
        "tightness": scored["crop_tightness"],
        "zero_edit": scored["zero_edit"],
        "error_class": scored["error_class"],
        "runtime_seconds": runtime,
        # kept for the micro-averaged summaries
        "_raw": {
            k: scored[k]
            for k in (
                "true_positive", "false_positive", "false_negative",
                "strict_true_positive", "strict_false_positive", "strict_false_negative",
                "iou_sum", "intersection_area_sum", "expected_area_sum", "actual_area_sum",
                "assigned_count", "count_correct",
            )
        },
    }


def aggregate(rows: list[dict[str, Any]]) -> dict[str, Any]:
    """Aggregates over per-scan rows from :func:`public_row`."""
    if not rows:
        raise ValueError("cannot aggregate zero scans")
    micro = summarize(
        [{**r["_raw"], "expected": r["expected"], "detected": r["detected"],
          "runtime_seconds": r["runtime_seconds"]} for r in rows]
    )
    bq = np.array([r["box_quality"] for r in rows])
    runtime = np.array([r["runtime_seconds"] for r in rows])
    mass = {name: 0.0 for name in ERROR_CLASSES if name != "ok"}
    for r in rows:
        if r["error_class"] != "ok":
            mass[r["error_class"]] += 1.0 - r["box_quality"]
    total_mass = sum(mass.values())
    return {
        "scans": len(rows),
        "mean_bq": float(bq.mean()),
        "zero_edit_rate": sum(r["zero_edit"] for r in rows) / len(rows),
        "box_quality_micro": micro["box_quality"],
        "f1_50": micro["f1"],
        "f1_85": micro["strict_f1"],
        "count_accuracy": sum(r["count_correct"] for r in rows) / len(rows),
        "coverage": micro["content_coverage"],
        "tightness": micro["crop_tightness"],
        "error_mass": {k: v for k, v in mass.items()},
        "error_mass_share": {k: (v / total_mass if total_mass else 0.0) for k, v in mass.items()},
        "error_counts": {c: sum(r["error_class"] == c for r in rows) for c in ERROR_CLASSES},
        "runtime_p50": float(np.percentile(runtime, 50)),
        "runtime_p95": float(np.percentile(runtime, 95)),
    }
