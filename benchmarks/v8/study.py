"""Score CPU predictions on held-out albums, with both exploratory and app area limits."""

import argparse
import json
import time
from pathlib import Path

import cv2
import numpy as np

from benchmarks.hillclimb import manifest, metrics, stats
from benchmarks.v8.evaluate import v7_boxes
from scansplitter.detector_v8.local import decode, grayscale


def inputs(run, cases):
    for fold, (_, test) in enumerate(stats.group_kfold([c["group"] for c in cases])):
        with np.load(run / f"cpu{fold}.npz") as data:
            if list(data["ids"]) != [cases[i]["id"] for i in test]:
                raise ValueError("Split mismatch")
            for i, prob, runtime in zip(test, data["prob"], data["runtime"], strict=True):
                yield fold, cases[i], prob, runtime


def run_study(run):
    cases = manifest.cases_for_tier(manifest.load(), "dev")
    rows = {"v7": [], "adaptive": [], "standard": []}
    folds = []
    for fold, case, prob, runtime in inputs(run, cases):
        folds.append(fold)
        image = cv2.imread(case["image"], cv2.IMREAD_COLOR | cv2.IMREAD_IGNORE_ORIENTATION)
        size = image.shape[1::-1]
        start = time.perf_counter()
        boxes = decode(prob, grayscale(image), size)
        standard = [b for b in boxes if 0.02 <= b[2] * b[3] / (size[0] * size[1]) <= 0.80]
        elapsed = float(runtime + time.perf_counter() - start)
        for key, pred in [("v7", v7_boxes(case)), ("adaptive", boxes), ("standard", standard)]:
            score = metrics.score_scan(case["rectangles"], pred)
            rows[key].append(metrics.public_row(case, score, elapsed))
    model_bytes = (run / "encoder.pt").stat().st_size + (run / "full.pt").stat().st_size
    report = {"model_bytes": model_bytes}
    base = [s["box_quality"] for s in rows["v7"]]
    for name, scans in rows.items():
        summary = metrics.aggregate(scans)
        bq = np.array([r["box_quality"] for r in scans])
        means = [float(bq[np.array(folds) == i].mean()) for i in sorted(set(folds))]
        summary.update(
            fold_bq=means, fold_mean=float(np.mean(means)), fold_std=float(np.std(means))
        )
        if name == "v7":
            del summary["runtime_p50"], summary["runtime_p95"]
        else:
            summary["large_regressions"] = int(np.sum(bq - np.array(base) < -0.15))
            summary["dev_checks"] = stats.acceptance_rule(
                bq, base, summary["runtime_p95"], model_bytes=model_bytes
            )
        report[name] = summary
        print(
            name,
            {k: summary[k] for k in ("mean_bq", "zero_edit_rate", "count_accuracy", "f1_50")},
            summary.get("large_regressions"),
        )
    (run / "report.json").write_text(json.dumps(report, indent=2) + "\n")


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("run", type=Path)
    cv2.setNumThreads(1)
    run_study(p.parse_args().run)
