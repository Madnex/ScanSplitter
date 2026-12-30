"""Evaluate frozen local variants on a separately labeled public sample."""

import argparse
import json
import time
from pathlib import Path

import cv2
import numpy as np

from benchmarks.hillclimb import cache, metrics
from benchmarks.v8.archive_data import archive_cases

MANIFEST = "5bd40bf051a7a438fda546fd705cf8faf323b186a29a885a74fe58f82cdea442"


def interval(rows, reference=None):
    """Resample whole albums, preserving page weights and pairing."""
    groups = sorted({r["group"] for r in rows})
    if reference is not None and [r["id"] for r in rows] != [r["id"] for r in reference]:
        raise ValueError("Mismatched pages")
    values = np.array([r["box_quality"] for r in rows])
    if reference is not None:
        values -= np.array([r["box_quality"] for r in reference])
    membership = np.array([[r["group"] == g for r in rows] for g in groups])
    draws = np.random.default_rng(0).integers(len(groups), size=(10000, len(groups)))
    totals = (membership @ values)[draws].sum(1)
    sizes = membership.sum(1)[draws].sum(1)
    return np.percentile(totals / sizes, [2.5, 97.5]).tolist()


def summarize(rows):
    report = {}
    for name, pages in rows.items():
        result = metrics.aggregate(pages)
        if name != "combined":
            del result["runtime_p50"], result["runtime_p95"]
        result["album_bootstrap_95"] = interval(pages)
        result["by_print_count"] = {}
        for label, subset in [
            ("empty", [r for r in pages if not r["expected"]]),
            ("single", [r for r in pages if r["expected"] == 1]),
            ("multiple", [r for r in pages if r["expected"] > 1]),
        ]:
            if subset:
                result["by_print_count"][label] = metrics.aggregate(subset)["mean_bq"]
        report[name] = result
    report["combined_minus_original_95"] = interval(rows["combined"], rows["original"])
    return report


def evaluate(base, boundary, dataset):
    import torch

    from benchmarks.v8 import inference, train_boundary
    from benchmarks.v8.boundary_study import read, rescale
    from scansplitter.detector_v8 import layout, local

    if cache.sha256_file(dataset / "pages.json") != MANIFEST:
        raise ValueError("Frozen manifest mismatch")
    weights = [base / "encoder.pt", base / "full.pt", boundary / "edge5.pt"]
    cv2.setNumThreads(1)
    torch.set_num_threads(6)
    net, head = inference.restore(*weights[:2])
    edge = train_boundary.restore(weights[2])
    rows = {k: [] for k in ["original", "filtered", "combined", "standard"]}
    for j, c in enumerate(archive_cases(dataset)):
        image = read(c)
        start = time.perf_counter()
        p = inference.predict(net, head, image)
        g = local.grayscale(image)
        boxes = local.decode(p, g, g.shape[::-1], archive_filter=True)
        combined = train_boundary.adjust(edge, g, layout.recover(p, g, boxes))
        scale = max(c["image_size"]) / max(g.shape)
        pred = rescale(combined, scale)
        elapsed = time.perf_counter() - start
        standard = [b for b in pred if 0.02 <= b[2] * b[3] / np.prod(c["image_size"]) <= 0.80]
        for k, b in zip(
            rows,
            [local.decode(p, g, c["image_size"]), rescale(boxes, scale), pred, standard],
            strict=True,
        ):
            rows[k].append(
                metrics.public_row(
                    c, metrics.score_scan(c["rectangles"], b), elapsed if k == "combined" else 0
                )
            )
        if j % 10 == 0:
            print(j, flush=True)
    return dict(weights={f.name: cache.sha256_file(f) for f in weights}, rows=rows)


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    for arg in ("base", "boundary", "dataset", "output"):
        p.add_argument(arg, type=Path)
    args = p.parse_args()
    args.output.mkdir(parents=True, exist_ok=False)
    data = evaluate(args.base, args.boundary, args.dataset)
    (args.output / "scores.json").write_text(json.dumps(data, indent=2) + "\n")
    (args.output / "report.json").write_text(json.dumps(summarize(data["rows"]), indent=2) + "\n")
