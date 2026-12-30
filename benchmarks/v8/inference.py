"""Recompute held-out masks on CPU from compact checkpoints."""

import argparse
import time
from functools import partial
from pathlib import Path

import cv2
import numpy as np
import torch

from benchmarks.hillclimb import stats
from benchmarks.v8.train import decoder
from benchmarks.v8.transfer import architecture, backbone, dev, extract, prepare


def pack(weights, output):
    net = backbone(weights, "cpu")
    torch.save(net.half().state_dict(), output)


def restore(weights, head_path):
    net = architecture()
    net.load_state_dict(torch.load(weights, weights_only=True, map_location="cpu"))
    head = decoder(1152)
    head.load_state_dict(torch.load(head_path, weights_only=True, map_location="cpu"))
    return net.eval(), head.eval()


@torch.inference_mode()
def predict(net, head, image):
    canvas = prepare(image)
    features = extract(net, torch.from_numpy(canvas[None]))
    return head(features).sigmoid()[0, 0].numpy()


def embed(net, patches, device="cpu"):
    with torch.inference_mode():
        images = torch.from_numpy(np.stack(patches)).to(device)
        return extract(net, images).mean((2, 3)).cpu().numpy()


def embedder(net, device="cpu"):
    return partial(embed, net, device=device)


def ensemble(edge, tilt):
    """Average two boundary models, in the form scansplitter.detector_v8 expects."""

    def predict(samples):
        with torch.inference_mode():
            x = torch.from_numpy(samples)
            return ((edge(x) + tilt(x)) * 0.5).numpy()

    return predict


def evaluate(weights, run):
    cases = dev()
    pack(weights, run / "encoder.pt")
    for fold, (_, test) in enumerate(stats.group_kfold([c["group"] for c in cases])):
        ids = [cases[i]["id"] for i in test]
        with np.load(run / f"fold{fold}.npz") as data:
            if list(data["ids"]) != ids:
                raise ValueError("Fold mismatch")
        net, head = restore(run / "encoder.pt", run / f"head{fold}.pt")
        probs = []
        runtimes = []
        for i in test:
            image = cv2.imread(cases[i]["image"], cv2.IMREAD_COLOR | cv2.IMREAD_IGNORE_ORIENTATION)
            start = time.perf_counter()
            probs.append(predict(net, head, image))
            runtimes.append(time.perf_counter() - start)
        np.savez_compressed(run / f"cpu{fold}.npz", ids=ids, prob=probs, runtime=runtimes)
        print(fold, np.percentile(runtimes, [50, 95]), flush=True)


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("weights", type=Path)
    p.add_argument("run", type=Path)
    cv2.setNumThreads(1)
    torch.set_num_threads(6)
    evaluate(**vars(p.parse_args()))
