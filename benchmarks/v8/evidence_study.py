"""Measure the frozen page checks with dev fold heads and external full-dev heads."""

import argparse
import json
import time
from pathlib import Path

import cv2
import numpy as np
import torch

from benchmarks.hillclimb import cache, manifest, metrics, stats
from benchmarks.v8 import inference, train_boundary
from benchmarks.v8.archive_data import archive_cases
from benchmarks.v8.blind_study import MANIFEST, interval
from benchmarks.v8.boundary_study import archive_inputs, read, rescale
from benchmarks.v8.candidate import decode_page
from benchmarks.v8.study import inputs
from scansplitter.detector_v8.local import grayscale


def blind_inputs(base, dataset):
    if cache.sha256_file(dataset / "pages.json") != MANIFEST:
        raise ValueError("Frozen manifest mismatch")
    net, head = inference.restore(base / "encoder.pt", base / "full.pt")
    for case in archive_cases(dataset):
        image = read(case)
        start = time.perf_counter()
        prob = inference.predict(net, head, image)
        yield 5, case, prob, time.perf_counter() - start


def evaluate(source, edges):
    rows = {"previous": [], "enhanced": [], "standard": []}
    previous_fold = None
    for fold, case, prob, runtime in source:
        if fold != previous_fold:
            edge = train_boundary.restore(edges / f"edge{fold}.pt")
            previous_fold = fold
        image = read(case)
        start = time.perf_counter()
        gray = grayscale(image)
        scale = max(case["image_size"]) / max(gray.shape)
        boxes = rescale(decode_page(prob, gray, edge, enhanced=True), scale)
        elapsed = float(runtime + time.perf_counter() - start)
        previous = rescale(decode_page(prob, gray, edge), scale)
        standard = [b for b in boxes if 0.02 <= b[2] * b[3] / np.prod(case["image_size"]) <= 0.80]
        for key, pred in (("previous", previous), ("enhanced", boxes), ("standard", standard)):
            result = metrics.score_scan(case["rectangles"], pred)
            rows[key].append(metrics.public_row(case, result, elapsed if key == "enhanced" else 0))
    return rows


def study(root, output, device):
    output.mkdir(exist_ok=True)
    base = root / "v8-dino-01"
    edges = root / "v8-boundary-01"
    dev = manifest.cases_for_tier(manifest.load(), "dev")
    expected = [
        [dev[i]["id"] for i in test] for _, test in stats.group_kfold([c["group"] for c in dev])
    ]
    if json.loads((edges / "folds.json").read_text()) != expected:
        raise ValueError("Boundary split mismatch")
    sources = {
        "dev": inputs(base, dev),
        "archive": archive_inputs(base, root / "v8-archive-01", device),
        "covers": archive_inputs(base, root / "v8-covers-01", device),
        "blind": blind_inputs(base, root / "v8-blind-01"),
    }
    report = {}
    for name, source in sources.items():
        rows = evaluate(source, edges)
        current = rows["enhanced"]
        previous = rows["previous"]
        summary = {}
        for key, pages in rows.items():
            r = metrics.aggregate(pages)
            if key != "enhanced" or name not in ("dev", "blind"):
                del r["runtime_p50"], r["runtime_p95"]
            r["by_print_count"] = {}
            for n, label in enumerate(["empty", "single", "multiple"]):
                subset = [p for p in pages if min(p["expected"], 2) == n]
                if subset:
                    r["by_print_count"][label] = float(np.mean([p["box_quality"] for p in subset]))
            summary[key] = r
        summary["delta_95"] = interval(current, previous)
        if name == "blind":
            ref = json.loads((root / "v8-claude-01/combined-scores.json").read_text())
            summary["opus_minus_enhanced_95"] = interval(ref["opus"], current)
            if [r["id"] for r in previous] != [r["id"] for r in ref["local"]] or not np.allclose(
                [r["box_quality"] for r in previous], [r["box_quality"] for r in ref["local"]]
            ):
                raise ValueError("Previous local run not reproduced")
        if name == "dev":
            size = sum(
                p.stat().st_size
                for p in [base / "encoder.pt", base / "full.pt", edges / "edge5.pt"]
            )
            summary["vs_previous"] = stats.acceptance_rule(
                [p["box_quality"] for p in current],
                [p["box_quality"] for p in previous],
                summary["enhanced"]["runtime_p95"],
                model_bytes=size,
            )
        report[name] = summary
        (output / f"{name}-scores.json").write_text(json.dumps(rows, indent=2) + "\n")
        (output / "report.json").write_text(json.dumps(report, indent=2) + "\n")
        print(
            name,
            summary["previous"]["mean_bq"],
            summary["enhanced"]["mean_bq"],
            summary["enhanced"]["by_print_count"],
            flush=True,
        )


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("root", type=Path)
    p.add_argument("output", type=Path)
    p.add_argument("--device", default="cpu")
    cv2.setNumThreads(1)
    torch.set_num_threads(6)
    study(**vars(p.parse_args()))
