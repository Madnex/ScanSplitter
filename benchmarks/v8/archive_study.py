"""Measure the effect of extra labeled albums without changing the benchmark manifest."""

import argparse
import json
from pathlib import Path

import cv2
import numpy as np
import torch

from benchmarks.hillclimb import cache, metrics, stats
from benchmarks.v8.archive_data import archive_cases, splits
from benchmarks.v8.compare_views import summarize
from benchmarks.v8.train import decoder, fit
from benchmarks.v8.transfer import dev, feature_path
from scansplitter.detector_v8.geometry import GRID, target
from scansplitter.detector_v8.local import decode, grayscale


def run(root, archive, baseline, output, device):
    cv2.setNumThreads(1)
    torch.set_num_threads(4)
    original, extra = dev(), archive_cases(archive)
    if {cache.sha256_file(Path(c["image"])) for c in original} & {c["id"] for c in extra}:
        raise ValueError("New collection contains existing dev scans")
    cases = original + extra
    output.mkdir()
    x = torch.empty((len(cases), 1152, GRID, GRID), device=device, dtype=torch.float16)
    for i, c in enumerate(cases):
        x[i] = torch.from_numpy(np.load(feature_path(root, c)))
    y = torch.tensor(
        np.stack([target(c["rectangles"], c["image_size"]) for c in cases]), device=device
    ).float()[:, None]
    report = {}
    for name, fold, train, test in splits(original, extra):
        if fold == 0:
            rows = {"original": [], "expanded": [], "filtered": []}
            folds = []
        old = decoder(x.shape[1])
        checkpoint = "full.pt" if name == "archive" else f"head{fold}.pt"
        if name == "dev":
            with np.load(baseline / f"fold{fold}.npz") as data:
                if list(data["ids"]) != [cases[i]["id"] for i in test]:
                    raise ValueError("Original dev fold mismatch")
        old.load_state_dict(torch.load(baseline / checkpoint, weights_only=True))
        new = fit(x, y, train, 15, fold).cpu()
        torch.save(
            {"head": new.state_dict(), "test_ids": [cases[i]["id"] for i in test]},
            output / f"{name}-{fold}.pt",
        )
        with torch.inference_mode():
            for i in test:
                c = cases[i]
                image = cv2.imread(c["image"], cv2.IMREAD_COLOR | cv2.IMREAD_IGNORE_ORIENTATION)
                if image.shape[1::-1] != tuple(c["image_size"]):
                    raise ValueError("Unexpected dimensions")
                gray = grayscale(image)
                feature = x[i : i + 1].cpu().float()
                folds.append(fold)
                for key, head in [("original", old.eval()), ("expanded", new)]:
                    mask = head(feature).sigmoid()[0, 0].numpy()
                    for variant in ("original", "filtered") if key == "original" else ("expanded",):
                        boxes = decode(
                            mask, gray, c["image_size"], archive_filter=variant == "filtered"
                        )
                        score = metrics.score_scan(c["rectangles"], boxes)
                        rows[variant].append(metrics.public_row(c, score, 0))
        result = {key: summarize(values, folds) for key, values in rows.items()}
        result["paired"] = stats.paired_bootstrap(
            *[[r["box_quality"] for r in rows[k]] for k in ("expanded", "original")]
        )
        report[name] = result
        print(
            name,
            fold,
            [(k, result[k]["mean_bq"], result[k]["count_accuracy"]) for k in rows],
            flush=True,
        )
    (output / "report.json").write_text(json.dumps(report, indent=2) + "\n")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    for key in ("root", "archive", "baseline", "output"):
        parser.add_argument(key, type=Path)
    parser.add_argument("--device", default="cpu")
    run(**vars(parser.parse_args()))
