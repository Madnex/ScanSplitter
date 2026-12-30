"""Measure generalization to held-out scans in their original and transformed views."""

import argparse
import json
from pathlib import Path

import cv2
import numpy as np
import torch

from benchmarks.hillclimb import metrics, stats
from benchmarks.v8.augment import alternate
from benchmarks.v8.train import decoder
from benchmarks.v8.transfer import SIDE, dev, feature_path
from scansplitter.detector_v8.local import decode, grayscale


def summarize(rows, folds):
    result = metrics.aggregate(rows)
    del result["runtime_p50"], result["runtime_p95"]
    means = [
        np.mean([r["box_quality"] for r, f in zip(rows, folds, strict=True) if f == fold])
        for fold in sorted(set(folds))
    ]
    result.update(fold_bq=means, fold_mean=float(np.mean(means)), fold_std=float(np.std(means)))
    return result


@torch.inference_mode()
def compare(augmented, baseline, trial):
    torch.set_num_threads(4)
    cv2.setNumThreads(1)
    cases = dev()
    rows = {view: {"baseline": [], "trial": []} for view in ("original", "alternate")}
    folds = []
    for fold, (_, test) in enumerate(stats.group_kfold([c["group"] for c in cases])):
        models = {}
        original = {}
        for name, run in [("baseline", baseline), ("trial", trial)]:
            model = decoder(1152)
            model.load_state_dict(torch.load(run / f"head{fold}.pt", weights_only=True))
            models[name] = model.eval()
            with np.load(run / f"fold{fold}.npz") as data:
                if list(data["ids"]) != [cases[i]["id"] for i in test]:
                    raise ValueError("Fold mismatch")
                original[name] = data["prob"]
        for j, i in enumerate(test):
            folds.append(fold)
            c = cases[i]
            image = cv2.imread(c["image"], cv2.IMREAD_COLOR | cv2.IMREAD_IGNORE_ORIENTATION)
            gray = grayscale(image)
            aug, rects = alternate(image, c["rectangles"], c["id"], SIDE)
            transformed = grayscale(aug)
            features = torch.from_numpy(np.load(feature_path(augmented, c))).float()[None]
            for name, model in models.items():
                prob = model(features).sigmoid()[0, 0].numpy()
                for view, mask, g, size, truth in [
                    ("original", original[name][j], gray, c["image_size"], c["rectangles"]),
                    ("alternate", prob, transformed, (SIDE, SIDE), rects),
                ]:
                    pred = decode(mask, g, size)
                    score = metrics.score_scan(truth, pred)
                    rows[view][name].append(metrics.public_row(c, score, 0))
        print("fold", fold, flush=True)
    report = {}
    for view, variants in rows.items():
        result = {name: summarize(scans, folds) for name, scans in variants.items()}
        result["paired"] = stats.paired_bootstrap(
            *[[r["box_quality"] for r in variants[name]] for name in ("trial", "baseline")]
        )
        report[view] = result
        print(
            view,
            [
                (k, v["mean_bq"], v["count_accuracy"], v["zero_edit_rate"])
                for k, v in result.items()
                if k != "paired"
            ],
            result["paired"],
        )
    (trial / "views.json").write_text(json.dumps(report, indent=2) + "\n")


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    for arg in ("augmented", "baseline", "trial"):
        p.add_argument(arg, type=Path)
    compare(**vars(p.parse_args()))
