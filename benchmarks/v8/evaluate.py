"""Measure standalone detections and coverage complementary to default v7."""

import argparse
import json
import time
from pathlib import Path

import cv2
import numpy as np
import torch

from benchmarks.evaluate import as_rect
from benchmarks.hillclimb import cache, evaluator, manifest, metrics, stats
from benchmarks.v8.train import backbone, decoder, features, prepare
from scansplitter.benchmark_metrics import rotated_iou
from scansplitter.detector_v7 import _tighten_rect
from scansplitter.detector_v8.geometry import interior_support, proposals
from scansplitter.edge_snap import SnapConfig, _gray_work, snap_rect


def refine(image, boxes):
    cfg = SnapConfig(allow_outward=True, search_frac=0.04)
    gray, scale = _gray_work(image, cfg.work_max)
    refined = []
    for box in boxes:
        snapped, _, _ = snap_rect(gray, tuple(box), scale, cfg)
        centre, dims, angle = _tighten_rect(gray, as_rect(snapped), scale)
        refined.append([*centre, *dims, angle])
    return refined


@torch.inference_mode()
def load_folds(directory, cases):
    net = backbone()
    for fold, (train, test) in enumerate(stats.group_kfold([c["group"] for c in cases])):
        checkpoint = torch.load(directory / f"head{fold}.pt", weights_only=True)
        for key, indices in (("train_ids", train), ("test_ids", test)):
            if checkpoint[key] != [cases[i]["id"] for i in indices]:
                raise ValueError("Fold does not match the current dev split")
        head = decoder(checkpoint["channels"])
        head.load_state_dict(checkpoint["head"])
        head.eval()
        for i in test:
            case = cases[i]
            image = cv2.imread(case["image"], cv2.IMREAD_COLOR | cv2.IMREAD_IGNORE_ORIENTATION)
            start = time.perf_counter()
            canvas, size = prepare(image)
            prob = head(features(net, torch.from_numpy(canvas[None]))).sigmoid()[0, 0].numpy()
            boxes = proposals(prob, size)
            raw = time.perf_counter() - start
            refined = refine(image, boxes)
            limited = [r for r in refined if 0.02 <= r[2] * r[3] / (size[0] * size[1]) <= 0.8]
            elapsed = time.perf_counter() - start
            supported = [r for r in limited if interior_support(prob, r, size) >= 0.8]
            yield (
                fold,
                case,
                {
                    "mobile": (boxes, raw),
                    "refined": (refined, elapsed),
                    "limited": (limited, elapsed),
                    "supported": (supported, time.perf_counter() - start),
                },
            )


def v7_boxes(case):
    root, _ = evaluator.cache_roots("dev")
    key = cache.prediction_key(
        cache.sha256_file(Path(case["image"])), "v7", {}, cache.source_hash("v7")
    )
    hit = cache.PredictionCache(root).get(key)
    if hit is None:
        raise ValueError("Run the default v7 dev evaluation to populate the prediction cache")
    return hit["rects"]


def matched(target, boxes):
    return any(rotated_iou(as_rect(target), as_rect(box)) >= 0.5 for box in boxes)


def supplement(base, learned):
    """Only add a proposal if it covers a previously empty part of the page."""
    return base + [
        r for r in learned if all(rotated_iou(as_rect(r), as_rect(b)) < 0.05 for b in base)
    ]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path)
    args = parser.parse_args()
    cases = manifest.cases_for_tier(manifest.load(), "dev")
    torch.set_num_threads(4)
    cv2.setNumThreads(1)
    rows = {}
    folds = []
    missed = recovered = 0
    for fold, case, predictions in load_folds(args.directory, cases):
        folds.append(fold)
        base = v7_boxes(case)
        boxes, _ = predictions["mobile"]
        for rect in case["rectangles"]:
            if not matched(rect, base):
                missed += 1
                recovered += int(matched(rect, boxes))
        variants = {"v7": (base, 0), **predictions, "supplement": (supplement(base, boxes), 0)}
        for name, (result, elapsed) in variants.items():
            score = metrics.score_scan(case["rectangles"], result)
            rows.setdefault(name, []).append(metrics.public_row(case, score, elapsed))
    report = {"missed_by_v7": missed, "covered_by_mobile": recovered}
    for name, scans in rows.items():
        summary = metrics.aggregate(scans)
        for key in ("runtime_p50", "runtime_p95"):
            if name in ("v7", "supplement"):
                del summary[key]
        bq = np.array([s["box_quality"] for s in scans])
        means = [float(bq[np.array(folds) == i].mean()) for i in sorted(set(folds))]
        summary.update(
            fold_bq=means, fold_mean=float(np.mean(means)), fold_std=float(np.std(means))
        )
        if name != "v7":
            baseline = [s["box_quality"] for s in rows["v7"]]
            summary["paired"] = stats.paired_bootstrap(bq, baseline)
            summary["large_regressions"] = int(np.sum(bq - np.array(baseline) < -0.15))
        report[name] = summary
        print(
            name,
            {
                k: round(summary[k], 4)
                for k in ("mean_bq", "zero_edit_rate", "count_accuracy", "f1_50", "fold_std")
            },
            summary.get("paired"),
            summary.get("large_regressions"),
        )
    print("covered", recovered, "of", missed)
    (args.directory / "report.json").write_text(json.dumps(report, indent=2) + "\n")


if __name__ == "__main__":
    main()
