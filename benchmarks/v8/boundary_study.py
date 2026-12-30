"""Cross-fit edge heads on dev and run a separate archive sensitivity check."""

import argparse
import json
import time
from pathlib import Path

import cv2
import numpy as np
import torch

from benchmarks.hillclimb import manifest, metrics, stats
from benchmarks.v8 import inference, train_boundary
from benchmarks.v8.archive_data import archive_cases
from benchmarks.v8.evaluate import v7_boxes
from benchmarks.v8.study import inputs
from scansplitter.detector_v8 import boundary, layout
from scansplitter.detector_v8.local import decode, grayscale


def read(case):
    return cv2.imread(case["image"], cv2.IMREAD_COLOR | cv2.IMREAD_IGNORE_ORIENTATION)


def rescale(boxes, scale):
    return [[x * scale, y * scale, w * scale, h * scale, a] for x, y, w, h, a in boxes]


def fit(run, cases, device):
    run.mkdir(parents=True, exist_ok=False)
    samples = []
    splits = list(stats.group_kfold([c["group"] for c in cases]))
    for fold, (_, test) in enumerate(splits):
        for i in test:
            case = cases[i]
            gray = grayscale(read(case))
            for box in rescale(case["rectangles"], max(gray.shape) / max(case["image_size"])):
                samples.append((fold, boundary.profiles(gray, box, 2 * boundary.RADIUS)))
    for fold in range(len(splits) + 1):
        data = np.concatenate([x for f, x in samples if f != fold])
        net = train_boundary.train(data, device, seed=fold)
        torch.save(net.state_dict(), run / f"edge{fold}.pt")
    (run / "folds.json").write_text(
        json.dumps([[cases[i]["id"] for i in test] for _, test in splits])
    )


@torch.inference_mode()
def archive_inputs(base, archive, device):
    net, head = inference.restore(base / "encoder.pt", base / "full.pt")
    net.to(device)
    head.to(device)
    for case in archive_cases(archive):
        canvas = inference.prepare(read(case))
        features = inference.extract(net, torch.from_numpy(canvas[None]).to(device))
        yield 5, case, head(features).sigmoid()[0, 0].cpu().numpy(), 0.0


def evaluate(source, run, model_bytes, dev):
    rows = {key: [] for key in ["baseline", "grid", "edge", "combined", "standard"]}
    folds = []
    incumbent = []
    for fold, case, prob, runtime in source:
        if not folds or fold != folds[-1]:
            net = train_boundary.restore(run / f"edge{fold}.pt")
        folds.append(fold)
        image = read(case)
        start = time.perf_counter()
        gray = grayscale(image)
        scale = max(image.shape[:2]) / max(gray.shape)
        boxes = decode(prob, gray, gray.shape[::-1], archive_filter=True)
        grid = layout.recover(prob, gray, boxes)
        combined = train_boundary.adjust(net, gray, grid)
        elapsed = float(runtime + time.perf_counter() - start)
        edge = combined if grid is boxes else train_boundary.adjust(net, gray, boxes)
        standard = [
            b
            for b in combined
            if 0.02 <= b[2] * b[3] * scale**2 / (image.shape[0] * image.shape[1]) <= 0.8
        ]
        for key, pred in zip(rows, [boxes, grid, edge, combined, standard], strict=True):
            score = metrics.score_scan(case["rectangles"], rescale(pred, scale))
            rows[key].append(metrics.public_row(case, score, elapsed))
        if dev:
            incumbent.append(metrics.score_scan(case["rectangles"], v7_boxes(case))["box_quality"])
    report = {}
    for key, scans in rows.items():
        summary = metrics.aggregate(scans)
        if not dev or key != "combined":
            del summary["runtime_p50"], summary["runtime_p95"]
        bq = np.array([r["box_quality"] for r in scans])
        summary["fold_bq"] = [float(bq[np.array(folds) == f].mean()) for f in sorted(set(folds))]
        report[key] = summary
        print(
            key,
            summary["mean_bq"],
            summary["zero_edit_rate"],
            summary["count_accuracy"],
            flush=True,
        )
    scores = np.array([r["box_quality"] for r in rows["combined"]])
    baseline = np.array([r["box_quality"] for r in rows["baseline"]])
    report["change"] = stats.paired_bootstrap(scores, baseline)
    if dev:
        for name, ref in [("v7", incumbent), ("baseline", baseline)]:
            report["vs_" + name] = stats.acceptance_rule(
                scores, ref, report["combined"]["runtime_p95"], model_bytes=model_bytes
            )
            report["vs_" + name]["large_regressions"] = int(
                np.sum(scores - np.asarray(ref) < -0.15)
            )
    return report


def study(base, archive, run, device, reuse):
    cases = manifest.cases_for_tier(manifest.load(), "dev")
    if not reuse:
        fit(run, cases, device)
    expected = [
        [cases[i]["id"] for i in test] for _, test in stats.group_kfold([c["group"] for c in cases])
    ]
    if json.loads((run / "folds.json").read_text()) != expected:
        raise ValueError("Boundary split mismatch")
    size = sum(p.stat().st_size for p in (base / "encoder.pt", base / "full.pt", run / "edge5.pt"))
    report = {"model_bytes": size, "archive_device": device}
    report["dev"] = evaluate(inputs(base, cases), run, size, True)
    report["archive"] = evaluate(archive_inputs(base, archive, device), run, size, False)
    (run / "report.json").write_text(json.dumps(report, indent=2) + "\n")


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    for name in ("base", "archive", "run"):
        p.add_argument(name, type=Path)
    p.add_argument("--device", default="cpu")
    p.add_argument("--reuse", action="store_true")
    cv2.setNumThreads(1)
    torch.set_num_threads(6)
    study(**vars(p.parse_args()))
