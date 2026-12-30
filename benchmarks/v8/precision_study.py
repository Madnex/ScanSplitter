"""Cross-fit a second edge head on perturbed angles and measure crop quality."""

import argparse
import json
import time
from pathlib import Path

import cv2
import numpy as np
import torch

from benchmarks.hillclimb import cache, metrics, stats
from benchmarks.v8 import inference, train_boundary
from benchmarks.v8.archive_data import archive_cases
from benchmarks.v8.blind_study import MANIFEST, interval
from benchmarks.v8.boundary_study import read, rescale
from benchmarks.v8.candidate import decode_page, predict_boxes
from benchmarks.v8.study import inputs
from scansplitter.detector_v8 import boundary, crops, verifier
from scansplitter.detector_v8.local import grayscale


def fit(out, cases, device):
    out.mkdir(parents=True, exist_ok=False)
    rng = np.random.default_rng(42)
    samples, folds = [], []
    for fold, (_, test) in enumerate(stats.group_kfold([c["group"] for c in cases])):
        folds.append([cases[i]["id"] for i in test])
        for i in test:
            case = cases[i]
            gray = grayscale(read(case))
            for box in rescale(case["rectangles"], max(gray.shape) / max(case["image_size"])):
                for delta in (0, rng.normal(0, 0.6), rng.normal(0, 1.3)):
                    tilted = [*box[:4], box[4] + delta]
                    samples.append((fold, boundary.profiles(gray, tilted, 2 * boundary.RADIUS)))
    for f in range(len(folds) + 1):
        data = np.concatenate([x for k, x in samples if k != f])
        net = train_boundary.train(data, device, seed=f, epochs=10)
        torch.save(net.state_dict(), out / f"a{f}.pt")
    (out / "folds.json").write_text(json.dumps(folds))


def record(rows, case, pred, elapsed, key_name="precision"):
    area = np.prod(case["image_size"])
    standard = [b for b in pred if 0.02 <= b[2] * b[3] / area <= 0.80]
    for key, boxes in ((key_name, pred), ("standard", standard)):
        rows[key].append(
            metrics.public_row(case, metrics.score_scan(case["rectangles"], boxes), elapsed)
        )


def summarize(rows, key_name="precision"):
    report = {key: metrics.aggregate(scans) for key, scans in rows.items()}
    for key in rows:
        if not report[key]["runtime_p95"]:
            for field in ("runtime_p50", "runtime_p95"):
                del report[key][field]
    report["change_95"] = interval(rows[key_name], rows["previous"])
    return report


@torch.inference_mode()
def development(root, out, device, *, with_crops=False):
    precision = root / "v8-precision-01" if with_crops else out
    key = "crops" if with_crops else "precision"
    base = root / "v8-dino-01"
    edges = root / "v8-boundary-01"
    checks = root / "v8-verifier-01"
    folds = json.loads((precision / "folds.json").read_text())
    if folds != json.loads((edges / "folds.json").read_text()):
        raise ValueError("Incompatible boundary folds")
    held = json.loads((checks / "folds.json").read_text())
    by_id = {scan: f for f, group in enumerate(held) for scan in group}
    weights = [np.load(checks / f"fold{i}.npy") for i in range(len(held))]
    models = [
        (
            train_boundary.restore(edges / f"edge{i}.pt"),
            train_boundary.restore(precision / f"a{i}.pt"),
        )
        for i in range(6)
    ]
    net, head = inference.restore(base / "encoder.pt", base / "full.pt")
    net.to(device)
    head.to(device)
    previous = json.loads((checks / "scores.json").read_text())
    size = sum(
        p.stat().st_size
        for p in (
            base / "encoder.pt",
            base / "full.pt",
            edges / "edge5.pt",
            checks / "full.npy",
            precision / "a5.pt",
        )
    )
    if with_crops:
        if held != json.loads((out / "folds.json").read_text()):
            raise ValueError("Crop fold mismatch")
        crop_weights = [np.load(out / f"crop{i}.npy") for i in range(len(held))]
        zoom_net, _ = inference.restore(base / "encoder.pt", base / "full.pt")
        previous = json.loads((precision / "scores.json").read_text())
        size += (out / "crop5.npy").stat().st_size
    report = {"model_bytes": size, "feature_device": device}
    results = {}
    archive = ((5, c, None, 0) for c in archive_cases(root / "v8-archive-01"))
    for tag, source in (("dev", inputs(base, inference.dev())), ("archive", archive)):
        old = {r["id"]: r for r in previous[tag]["precision" if with_crops else "verified"]}
        rows = results[tag] = {"previous": [], key: [], "standard": []}
        for f, case, prob, runtime in source:
            ident = case["id"]
            if tag == "dev" and (ident not in folds[f] or by_id[ident] != f):
                raise ValueError("Held-out fold mismatch")
            rows["previous"].append(old.pop(ident))
            image = read(case)
            features = inference.extract(
                net, torch.tensor(inference.prepare(image)[None], device=device)
            )
            if prob is None:
                prob = head(features).sigmoid()[0, 0].cpu().numpy()
            pooled_input = features[0].half().cpu().numpy()
            edge, tilt = models[f]
            start = time.perf_counter()
            gray = grayscale(image)
            boxes = decode_page(prob, gray, edge, enhanced=True, tilt=tilt)
            boxes = verifier.verify(weights[by_id[ident]], pooled_input, boxes, gray.shape[::-1])
            if with_crops:
                small = cv2.resize(image, gray.shape[::-1], interpolation=cv2.INTER_AREA)
                boxes = crops.adjust(
                    inference.embedder(zoom_net),
                    crop_weights[by_id[ident]],
                    weights[by_id[ident]],
                    pooled_input,
                    small,
                    boxes,
                )
            pred = rescale(boxes, max(case["image_size"]) / max(gray.shape))
            elapsed = float(runtime + time.perf_counter() - start) if tag == "dev" else 0
            record(rows, case, pred, elapsed, key)
        if old:
            raise ValueError("Missing reference pages")
        report[tag] = summarize(rows, key)
        if tag == "dev":
            report[tag]["checks"] = stats.acceptance_rule(
                *[[r["box_quality"] for r in rows[name]] for name in (key, "previous")],
                report[tag][key]["runtime_p95"],
                model_bytes=size,
            )
        print(tag, report[tag][key], flush=True)
    (out / "scores.json").write_text(json.dumps(results, indent=2) + "\n")
    (out / "report.json").write_text(json.dumps(report, indent=2) + "\n")


def external(root, out, *, with_crops=False):
    precision = root / "v8-precision-01" if with_crops else out
    key = "crops" if with_crops else "precision"
    dataset = root / "v8-blind-01"
    if cache.sha256_file(dataset / "pages.json") != MANIFEST:
        raise ValueError("Frozen manifest mismatch")
    cases = archive_cases(dataset)
    previous = json.loads((root / "v8-verifier-01/blind-scores.json").read_text())["verified"]
    if with_crops:
        previous = json.loads((precision / "blind-scores.json").read_text())["precision"]
    opus = json.loads((root / "v8-claude-01/combined-scores.json").read_text())["opus"]
    base = root / "v8-dino-01"
    net, head = inference.restore(base / "encoder.pt", base / "full.pt")
    edge = train_boundary.restore(root / "v8-boundary-01/edge5.pt")
    tilt = train_boundary.restore(precision / "a5.pt")
    weights = np.load(root / "v8-verifier-01/full.npy")
    crop_weights = np.load(out / "crop5.npy") if with_crops else None
    rows = {"previous": previous, key: [], "standard": []}
    torch.set_num_threads(6)
    for case in cases:
        image = read(case)
        start = time.perf_counter()
        boxes, scale = predict_boxes(
            net,
            head,
            image,
            edge,
            archive_filter=True,
            enhanced=True,
            weights=weights,
            tilt=tilt,
            crop_weights=crop_weights,
        )
        pred = rescale(boxes, scale)
        record(rows, case, pred, time.perf_counter() - start, key)
    report = summarize(rows, key)
    report[f"opus_minus_{key}_95"] = interval(opus, rows[key])
    report["tilt_sha256"] = cache.sha256_file(precision / "a5.pt")
    if with_crops:
        report["crop_sha256"] = cache.sha256_file(out / "crop5.npy")
    (out / "blind-scores.json").write_text(json.dumps(rows, indent=2) + "\n")
    (out / "blind.json").write_text(json.dumps(report, indent=2) + "\n")
    print(report[key])


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("root", type=Path)
    p.add_argument("output", type=Path)
    p.add_argument("--device", default="cpu")
    mode = p.add_mutually_exclusive_group()
    mode.add_argument("--reuse", action="store_true")
    mode.add_argument("--external", action="store_true")
    args = p.parse_args()
    cv2.setNumThreads(1)
    torch.set_num_threads(4)
    if args.external:
        external(args.root, args.output)
    else:
        if not args.reuse:
            fit(args.output, inference.dev(), args.device)
        development(args.root, args.output, args.device)
