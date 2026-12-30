"""Measure recovery of labeled photos without treating unmarked regions as negatives."""

import argparse
import json
from pathlib import Path

import cv2
import numpy as np
import torch

from benchmarks.hillclimb import metrics
from benchmarks.v8 import inference, train_boundary
from benchmarks.v8.boundary_study import read, rescale
from benchmarks.v8.candidate import decode_page
from benchmarks.v8.portrait_study import dataset
from scansplitter.detector_v8 import crops, verifier
from scansplitter.detector_v8.local import grayscale


@torch.inference_mode()
def recall(root, out, device):
    training = json.loads((out / "training.json").read_text())
    pages = dataset(root, bool(training.get("cutout_manifest")))
    base = root / "v8-dino-01"
    net, head = inference.restore(base / "encoder.pt", base / "full.pt")
    net.to(device)
    head.to(device)
    edge = train_boundary.restore(root / "v8-boundary-01/edge5.pt")
    tilt = train_boundary.restore(root / "v8-precision-01/a5.pt")
    weights = np.load(root / "v8-verifier-01/full.npy")
    models = {
        "previous": np.load(root / "v8-crops-02/crop5.npy"),
        "retrained": np.load(out / "crop5.npy"),
    }
    rows = []
    for case in pages:
        if case["split"] != "test":
            continue
        photos = [a["box"] for a in case["regions"] if a["photo"]]
        if not photos:
            continue
        tiny = [b for b in photos if b[2] * b[3] < 0.02 * np.prod(case["image_size"])]
        image = read(case)
        gray = grayscale(image)
        small = cv2.resize(image, gray.shape[::-1], interpolation=cv2.INTER_AREA)
        z = inference.extract(net, torch.tensor(inference.prepare(image)[None], device=device))
        prob = head(z).sigmoid()[0, 0].cpu().numpy()
        features = z[0].cpu().numpy()
        boxes = decode_page(prob, gray, edge, enhanced=True, tilt=tilt)
        boxes = verifier.verify(weights, features, boxes, gray.shape[::-1])
        row = dict(id=case["id"], group=case["group"], photos=len(photos), tiny=len(tiny))
        # Include every candidate available to the verifier, even rejected ones.
        extra = []
        if 1 <= len(boxes) <= 10:
            extra = crops.proposals(small, boxes)
            heat = np.einsum("c,chw->hw", weights[:-1], features, dtype=np.float32) + weights[-1]
            extra += crops.semantic(small, heat, boxes + extra)
        predictions = {"candidates": boxes + extra}
        for name, model in models.items():
            predictions[name] = crops.adjust(
                inference.embedder(net, device), model, weights, features, small, boxes
            )
        for name, found in predictions.items():
            pred = rescale(found, max(case["image_size"]) / max(gray.shape))
            row[name] = {
                key: metrics.score_scan(truth, pred)["true_positive"]
                for key, truth in (("photos", photos), ("tiny", tiny))
            }
        rows.append(row)
    report = {"device": device, "pages": rows}
    for key in ("photos", "tiny"):
        report[key] = {
            "labeled": sum(row[key] for row in rows),
            **{name: sum(row[name][key] for row in rows) for name in ("candidates", *models)},
        }
        print(key, report[key])
    (out / "recall.json").write_text(json.dumps(report, indent=2) + "\n")


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("root", type=Path)
    p.add_argument("out", type=Path)
    p.add_argument("--device", default="cpu")
    cv2.setNumThreads(1)
    torch.set_num_threads(4)
    recall(**vars(p.parse_args()))
