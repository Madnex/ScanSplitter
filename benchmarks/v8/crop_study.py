"""Cross-fit a crop-level verifier using the existing album and book splits."""

import argparse
import json
from pathlib import Path

import cv2
import numpy as np
import torch

from benchmarks.hillclimb import metrics
from benchmarks.v8 import inference, train_boundary, train_verifier
from benchmarks.v8.archive_data import archive_cases
from benchmarks.v8.boundary_study import read
from benchmarks.v8.candidate import decode_page
from benchmarks.v8.inference import embed, embedder
from benchmarks.v8.precision_study import development, external
from benchmarks.v8.regions import training_regions
from benchmarks.v8.verifier_study import sources
from scansplitter.detector_v8 import crops, verifier
from scansplitter.detector_v8.crops import patch
from scansplitter.detector_v8.local import grayscale


def training_data(root, device):
    base = root / "v8-dino-01"
    net, _ = inference.restore(base / "encoder.pt", base / "full.pt")
    net.to(device)
    folds = json.loads((root / "v8-verifier-01/folds.json").read_text())
    held = {s: i for i, g in enumerate(folds) for s in g}
    rng = np.random.default_rng(42)
    x, y, index = [], [], []
    batch = []
    for _, _, c, _ in sources(root):
        image = read(c)
        regions = list(training_regions(c))
        negatives = [b for b, label in regions if not label]
        for b in c["rectangles"]:
            batch.append(patch(image, b))
            y.append(1)
            index.append(held[c["id"]])
        for i in rng.choice(len(negatives), min(len(negatives), 8), replace=False):
            batch.append(patch(image, negatives[i]))
            y.append(0)
            index.append(held[c["id"]])
        if len(batch) >= 64:
            x.append(embed(net, batch, device))
            batch = []
    if batch:
        x.append(embed(net, batch, device))
    x, y, index = np.concatenate(x), np.array(y), np.array(index)
    return x, y, index, folds


def fit(root, out, device):
    out.mkdir(exist_ok=False)
    x, y, index, folds = training_data(root, device)
    print(x.shape, y.sum(), flush=True)
    for f in range(6):
        keep = index != f
        weights = train_verifier.fit(x[keep], y[keep])
        np.save(out / f"crop{f}.npy", weights)
        if f < 5:
            scores = x @ weights[:-1] + weights[-1]
            for label in (0, 1):
                print(
                    f,
                    label,
                    np.round(
                        np.percentile(scores[(~keep) & (y == label)], [0, 1, 5, 50, 95, 99, 100]), 2
                    ),
                    flush=True,
                )
    (out / "folds.json").write_text(json.dumps(folds))


def composites(r, byid):
    pages = archive_cases(r / "v8-drawings-01")
    donors = archive_cases(r / "v8-archive-01")
    for i, c in enumerate(pages[:40]):
        bg = cv2.resize(read(c), (1200, 1500), interpolation=cv2.INTER_AREA)
        sources = [d for d in donors if byid[d["id"]] == byid[c["id"]] and d["rectangles"]]
        d = sources[i % len(sources)]
        im = read(d)
        rect = []
        for j, (x, y, width, height) in enumerate(
            [
                (330, 380, 454, 530),
                (900, 1060, 380, 420),
                (160, 1200, 84, 108),
                (660, 810, 130, 100),
                (1020, 220, 60, 78),
            ]
        ):
            b = d["rectangles"][j % len(d["rectangles"])]
            tile = cv2.resize(patch(im, b)[:, :, ::-1], (width, height))
            mask = np.ones((height, width), np.uint8)
            if j >= 2 and (j + i) % 2:
                mask[:] = 0
                cv2.ellipse(
                    mask, (width // 2, height // 2), (width // 2, height // 2), 0, 0, 360, 1, -1
                )
            roi = bg[y - height // 2 : y + height // 2, x - width // 2 : x + width // 2]
            roi[mask > 0] = tile[mask > 0]
            rect.append([x, y, width, height, 0])
        yield dict(c, rectangles=rect, image_size=(1200, 1500)), bg


@torch.inference_mode()
def stress(root, out, device):
    """Diagnostic only. Pair each illustration with donor prints in the same held-out fold."""
    base = root / "v8-dino-01"
    net, head = inference.restore(base / "encoder.pt", base / "full.pt")
    net.to(device)
    head.to(device)
    edge = train_boundary.restore(root / "v8-boundary-01/edge5.pt")
    tilt = train_boundary.restore(root / "v8-precision-01/a5.pt")
    checks = root / "v8-verifier-01"
    folds = json.loads((checks / "folds.json").read_text())
    if folds != json.loads((out / "folds.json").read_text()):
        raise ValueError("Crop fold mismatch")
    held = {s: i for i, g in enumerate(folds) for s in g}
    rows = {"previous": [], "crops": []}
    for case, image in composites(root, held):
        f = held[case["id"]]
        weights = np.load(checks / f"fold{f}.npy")
        crop_weights = np.load(out / f"crop{f}.npy")
        z = inference.extract(net, torch.tensor(inference.prepare(image)[None], device=device))
        prob = head(z).sigmoid()[0, 0].cpu().numpy()
        features = z[0].half().cpu().numpy()
        boxes = decode_page(prob, grayscale(image), edge, enhanced=True, tilt=tilt)
        boxes = verifier.verify(weights, features, boxes, image.shape[1::-1])
        new = crops.adjust(
            embedder(net, device), crop_weights, weights, features, image, boxes
        )
        for key, pred in (("previous", boxes), ("crops", new)):
            rows[key].append(
                metrics.public_row(case, metrics.score_scan(case["rectangles"], pred), 0)
            )
    report = {}
    for key, pages in rows.items():
        report[key] = {
            field: sum(p["_raw"][field] for p in pages)
            for field in ("true_positive", "false_positive", "false_negative")
        }
        report[key]["mean_bq"] = metrics.aggregate(pages)["mean_bq"]
    print(report)
    (out / "stress.json").write_text(json.dumps(report, indent=2) + "\n")


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("root", type=Path)
    p.add_argument("output", type=Path)
    p.add_argument("--device", default="cpu")
    mode = p.add_mutually_exclusive_group()
    mode.add_argument("--external", action="store_true")
    mode.add_argument("--reuse", action="store_true")
    mode.add_argument("--stress", action="store_true")
    args = p.parse_args()
    cv2.setNumThreads(1)
    torch.set_num_threads(4)
    if args.external:
        external(args.root, args.output, with_crops=True)
    elif args.stress:
        stress(args.root, args.output, args.device)
    else:
        if not args.reuse:
            fit(args.root, args.output, args.device)
        development(args.root, args.output, args.device, with_crops=True)
