"""Cross-fit the photo verifier and evaluate its frozen weights on the public sample."""

import argparse
import json
import time
from pathlib import Path

import cv2
import numpy as np
import torch

from benchmarks.hillclimb import cache, metrics
from benchmarks.v8 import inference, train_boundary, train_verifier
from benchmarks.v8.archive_data import archive_cases
from benchmarks.v8.blind_study import MANIFEST, interval
from benchmarks.v8.boundary_study import read, rescale
from benchmarks.v8.candidate import decode_page, predict_boxes
from benchmarks.v8.regions import training_regions
from benchmarks.v8.study import inputs
from scansplitter.detector_v8 import verifier
from scansplitter.detector_v8.local import grayscale


def sources(root):
    for fold, case, prob, _ in inputs(root / "v8-dino-01", inference.dev()):
        yield "dev", fold, case, prob
    for name in ("archive", "covers", "drawings"):
        for case in archive_cases(root / f"v8-{name}-01"):
            yield name, 5, case, None


@torch.inference_mode()
def collect(root, device):
    base = root / "v8-dino-01"
    net, head = inference.restore(base / "encoder.pt", base / "full.pt")
    net.to(device)
    head.to(device)
    edges = [train_boundary.restore(root / f"v8-boundary-01/edge{i}.pt") for i in range(6)]
    pages = []
    x, y, index = [], [], []
    for i, (tag, fold, case, prob) in enumerate(sources(root)):
        image = read(case)
        gray = grayscale(image)
        size = gray.shape[::-1]
        z = inference.extract(net, torch.tensor(inference.prepare(image)[None], device=device))
        if prob is None:
            prob = head(z).sigmoid()[0, 0].cpu().numpy()
        features = z[0].half().cpu().numpy()
        scale = max(case["image_size"]) / max(size)
        training = dict(image_size=size, rectangles=rescale(case["rectangles"], 1 / scale))
        for box, label in training_regions(training):
            row = verifier.pool(features, box, size)
            if row is not None:
                x.append(row)
                y.append(label)
                index.append(i)
        boxes = decode_page(prob, gray, edges[fold], enhanced=True)
        crops = [verifier.pool(features, b, size) for b in boxes]
        pages.append(dict(tag=tag, fold=fold, case=case, boxes=rescale(boxes, scale), crops=crops))
        if i % 50 == 0:
            print("features", i, flush=True)
    return pages, np.stack(x), np.array(y), np.array(index)


def train(root, out, device):
    pages, x, y, index = collect(root, device)
    cases = [p["case"] for p in pages]
    if len({c["id"] for c in cases}) != len(cases):
        raise ValueError("Duplicate training scan")
    n = sum(p["tag"] == "dev" for p in pages)
    held = list(train_verifier.folds(cases[:n], cases[n:]))
    if sorted(i for fold in held for i in fold) != list(range(len(cases))):
        raise ValueError("Incomplete cross-validation")
    expected = json.loads((root / "v8-boundary-01/folds.json").read_text())
    rows = {}
    for f, test in enumerate(held):
        if [cases[i]["id"] for i in test if i < n] != expected[f]:
            raise ValueError("Boundary fold mismatch")
        keep = ~np.isin(index, test)
        weights = train_verifier.fit(x[keep], y[keep])
        np.save(out / f"fold{f}.npy", weights)
        for i in test:
            page = pages[i]
            sample = rows.setdefault(page["tag"], {"previous": [], "verified": []})
            boxes = page["boxes"]
            ok = verifier.has_photo(weights, page["crops"])
            for name, pred in (("previous", boxes), ("verified", boxes if ok else [])):
                sample[name].append(
                    metrics.public_row(
                        cases[i], metrics.score_scan(cases[i]["rectangles"], pred), 0
                    )
                )
    np.save(out / "full.npy", train_verifier.fit(x, y))
    report = {"photos": int(y.sum()), "negatives": int(len(y) - y.sum()), "device": device}
    for tag, sample in rows.items():
        report[tag] = summary(sample)
        print(tag, report[tag]["previous"]["mean_bq"], report[tag]["verified"]["mean_bq"])
    (out / "folds.json").write_text(json.dumps([[cases[i]["id"] for i in test] for test in held]))
    (out / "training.json").write_text(json.dumps(report, indent=2) + "\n")
    (out / "scores.json").write_text(json.dumps(rows, indent=2) + "\n")


def summary(rows):
    report = {}
    for name, pages in rows.items():
        agg = metrics.aggregate(pages)
        if not any(r["runtime_seconds"] for r in pages):
            del agg["runtime_p50"], agg["runtime_p95"]
        report[name] = agg
    report["change_95"] = interval(rows["verified"], rows["previous"])
    return report


def external(root, out):
    dataset = root / "v8-blind-01"
    if cache.sha256_file(dataset / "pages.json") != MANIFEST:
        raise ValueError("Frozen manifest mismatch")
    cases = archive_cases(dataset)
    previous = json.loads((root / "v8-evidence-01/blind-scores.json").read_text())["enhanced"]
    opus = json.loads((root / "v8-claude-01/combined-scores.json").read_text())["opus"]
    if any([r["id"] for r in rows] != [c["id"] for c in cases] for rows in (previous, opus)):
        raise ValueError("Reference pages differ")
    base = root / "v8-dino-01"
    net, head = inference.restore(base / "encoder.pt", base / "full.pt")
    edge = train_boundary.restore(root / "v8-boundary-01/edge5.pt")
    weights = np.load(out / "full.npy", allow_pickle=False)
    rows = {"previous": previous, "verified": [], "standard": []}
    torch.set_num_threads(6)
    for case in cases:
        image = read(case)
        start = time.perf_counter()
        boxes, scale = predict_boxes(
            net, head, image, edge, archive_filter=True, enhanced=True, weights=weights
        )
        pred = rescale(boxes, scale)
        elapsed = time.perf_counter() - start
        standard = [b for b in pred if 0.02 <= b[2] * b[3] / np.prod(case["image_size"]) <= 0.80]
        for name, boxes in (("verified", pred), ("standard", standard)):
            rows[name].append(
                metrics.public_row(case, metrics.score_scan(case["rectangles"], boxes), elapsed)
            )
    report = summary(rows)
    report["opus_minus_verified_95"] = interval(opus, rows["verified"])
    report["weights_sha256"] = cache.sha256_file(out / "full.npy")
    (out / "blind-scores.json").write_text(json.dumps(rows, indent=2) + "\n")
    (out / "blind.json").write_text(json.dumps(report, indent=2) + "\n")
    print("verified", report["verified"]["mean_bq"])


@torch.inference_mode()
def woodcuts(root, out):
    """Paired negative control on unseen books, sharing a single CPU feature pass."""
    dataset = root / "v8-woodcuts-01"
    digest = "317a8546d55558dd9e423a9eb2ab0c793fc97cf1e35a6cfb44d23becc50397c0"
    if cache.sha256_file(dataset / "pages.json") != digest:
        raise ValueError("Woodcut manifest mismatch")
    cases = archive_cases(dataset)
    base = root / "v8-dino-01"
    net, head = inference.restore(base / "encoder.pt", base / "full.pt")
    edge = train_boundary.restore(root / "v8-boundary-01/edge5.pt")
    weights = np.load(out / "full.npy", allow_pickle=False)
    rows = {"previous": [], "verified": []}
    torch.set_num_threads(6)
    for case in cases:
        image = read(case)
        gray = grayscale(image)
        z = inference.extract(net, torch.from_numpy(inference.prepare(image)[None]))
        prob = head(z).sigmoid()[0, 0].numpy()
        boxes = decode_page(prob, gray, edge, enhanced=True)
        verified = verifier.verify(weights, z[0].numpy(), boxes, gray.shape[::-1])
        for key, pred in (("previous", boxes), ("verified", verified)):
            rects = rescale(pred, max(case["image_size"]) / max(gray.shape))
            result = metrics.score_scan(case["rectangles"], rects)
            rows[key].append(metrics.public_row(case, result, 0))
    report = summary(rows)
    (out / "woodcuts.json").write_text(json.dumps(report, indent=2) + "\n")
    (out / "woodcuts-scores.json").write_text(json.dumps(rows, indent=2) + "\n")
    print("woodcuts", report["verified"]["mean_bq"])


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("root", type=Path)
    p.add_argument("output", type=Path)
    p.add_argument("--device", default="cpu")
    mode = p.add_mutually_exclusive_group()
    mode.add_argument("--external", action="store_true")
    mode.add_argument("--woodcuts", action="store_true")
    args = p.parse_args()
    cv2.setNumThreads(1)
    torch.set_num_threads(4)
    if args.woodcuts:
        woodcuts(args.root, args.output)
    elif args.external:
        external(args.root, args.output)
    else:
        args.output.mkdir(parents=True, exist_ok=False)
        train(args.root, args.output, args.device)
