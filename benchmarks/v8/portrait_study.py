"""Add public-domain portrait and ornament crops to the local crop classifier."""

import argparse
import json
from pathlib import Path

import cv2
import numpy as np
import torch

from benchmarks.hillclimb import cache, stats
from benchmarks.v8 import inference, train_verifier
from benchmarks.v8.archive_data import archive_cases
from benchmarks.v8.boundary_study import read
from benchmarks.v8.crop_study import training_data
from benchmarks.v8.portrait_data import cutout, measure, validate
from scansplitter.detector_v8 import crops

MANIFEST = "85b0200bf2f64c7a42311a755332bfab8a3090e49c4117e6784bf744abb64fc1"


CUTOUT_MANIFEST = "b3a284473e6e4879b5383d5dd2fc3230ded14f55fd1d5715fcf29ffbb7edaea8"


def dataset(root, cutouts=False):
    data = root / "v8-portrait-data-01"
    if cache.sha256_file(data / "pages.json") != MANIFEST:
        raise ValueError("Changed portrait manifest")
    pages = archive_cases(data)
    existing = list(inference.dev())
    for name in ("archive", "covers", "drawings", "blind", "woodcuts"):
        existing.extend(json.loads((root / f"v8-{name}-01/pages.json").read_text()))
    validate(pages, existing)
    if cutouts:
        extra = root / "v8-cutout-data-01"
        if cache.sha256_file(extra / "pages.json") != CUTOUT_MANIFEST:
            raise ValueError("Changed cutout manifest")
        more = archive_cases(extra)
        validate(more, existing + pages)
        pages.extend(more)
    return pages


def features(root, pages, device, augment):
    base = root / "v8-dino-01"
    net, _ = inference.restore(base / "encoder.pt", base / "full.pt")
    net.to(device)
    rng = np.random.default_rng(42)
    samples, labels, groups = [], [], []
    for c in pages:
        image = read(c)
        for a in c["regions"]:
            samples.append(crops.patch(image, a["box"]))
            labels.append(int(a["photo"]))
            groups.append(c["group"])
    views = [samples]
    if augment:
        for _ in range(2):
            views.append(
                [
                    cutout(p, rng) if y else np.rot90(p, int(rng.integers(1, 4)))
                    for p, y in zip(samples, labels, strict=True)
                ]
            )
    return (
        np.stack(
            [
                np.concatenate(
                    [inference.embed(net, v[i : i + 64], device) for i in range(0, len(v), 64)]
                )
                for v in views
            ]
        ),
        np.array(labels),
        groups,
    )


def combine(x, y, views, labels):
    return train_verifier.fit(
        np.concatenate([x, *views]), np.concatenate([y, *[labels] * len(views)])
    )


def fit(root, out, device, base_data, augmented, cutouts=False):
    x, y, index, folds = base_data
    pages = [c for c in dataset(root, cutouts) if c["split"] == "train"]
    views, labels, groups = features(root, pages, device, True)
    baseline = np.load(root / "v8-crops-02/crop5.npy")
    scores = {"previous": views[0] @ baseline[:-1] + baseline[-1]}
    for name, count in (("real", 1), ("augmented", 3)):
        pred = np.zeros(len(labels))
        for train, test in stats.group_kfold(groups):
            weights = combine(x, y, views[:count, train], labels[train])
            pred[test] = views[0, test] @ weights[:-1] + weights[-1]
        scores[name] = pred
    report = {k: measure(v, labels) for k, v in scores.items()}
    print(report, flush=True)
    out.mkdir(exist_ok=False)
    for f in range(6):
        keep = index != f
        weights = combine(x[keep], y[keep], views if augmented else views[:1], labels)
        np.save(out / f"crop{f}.npy", weights)
    (out / "folds.json").write_text(json.dumps(folds))
    (out / "training.json").write_text(
        json.dumps(
            dict(
                augmented=augmented,
                cv=report,
                manifest=MANIFEST,
                cutout_manifest=CUTOUT_MANIFEST if cutouts else None,
            ),
            indent=2,
        )
        + "\n"
    )


def evaluate(root, out, device):
    training = json.loads((out / "training.json").read_text())
    cutouts = bool(training.get("cutout_manifest"))
    pages = [c for c in dataset(root, cutouts) if c["split"] == "test"]
    views, labels, groups = features(root, pages, device, False)
    report = {}
    models = {"previous": root / "v8-crops-02", "retrained": out}
    if cutouts:
        models["portraits"] = root / "v8-portrait-01"
    tiny = np.array(
        [
            a["box"][2] * a["box"][3] < 0.02 * np.prod(c["image_size"])
            for c in pages
            for a in c["regions"]
        ]
    )
    for name, path in models.items():
        weights = np.load(path / "crop5.npy")
        scores = views[0] @ weights[:-1] + weights[-1]
        report[name] = measure(scores, labels)
        report[name]["tiny"] = measure(scores[tiny], labels[tiny])
        report[name]["sources"] = {
            g: measure(scores[np.array(groups) == g], labels[np.array(groups) == g])
            for g in sorted(set(groups))
        }
    print(report)
    (out / "held-out.json").write_text(json.dumps(report, indent=2) + "\n")


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("root", type=Path)
    p.add_argument("output", type=Path)
    p.add_argument("--device", default="cpu")
    p.add_argument("--augmented", action="store_true")
    p.add_argument("--cutouts", action="store_true")
    p.add_argument("--test", action="store_true")
    args = p.parse_args()
    cv2.setNumThreads(1)
    torch.set_num_threads(4)
    if args.test:
        evaluate(args.root, args.output, args.device)
    else:
        fit(
            args.root,
            args.output,
            args.device,
            training_data(args.root, args.device),
            args.augmented,
            args.cutouts,
        )
