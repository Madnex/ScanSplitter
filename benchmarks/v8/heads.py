"""Fit independent heads for the frozen-feature study."""

import argparse
from pathlib import Path

import numpy as np
import torch
from torch.nn import functional as F

from benchmarks.hillclimb import stats
from benchmarks.v8.train import fit
from benchmarks.v8.transfer import dev, feature_path
from scansplitter.detector_v8.geometry import GRID, target


def run(root, output, device, epochs, full, augmented=None):
    cases = dev()
    if epochs < 1:
        raise ValueError("epochs must be positive")
    if not full:
        output.mkdir()
    x = torch.empty((len(cases), 1152, GRID, GRID), device=device, dtype=torch.float16)
    for i, c in enumerate(cases):
        x[i] = torch.from_numpy(np.load(feature_path(root, c)))
    y = torch.tensor(
        np.stack([target(c["rectangles"], c["image_size"]) for c in cases]), device=device
    ).float()[:, None]
    y = F.interpolate(y, size=x.shape[-2:], mode="area")
    alternate = None
    if augmented:
        ax, ay = torch.empty_like(x), torch.empty_like(y)
        for i, c in enumerate(cases):
            path = feature_path(augmented, c)
            ax[i] = torch.from_numpy(np.load(path))
            ay[i, 0] = torch.from_numpy(np.load(path.with_suffix(".mask.npy")))
        alternate = ax, ay
    if full:
        target_path = output / "full.pt"
        if target_path.exists():
            raise FileExistsError(target_path)
        head = fit(x, y, list(range(len(cases))), epochs, 0, alternate)
        torch.save(head.cpu().state_dict(), target_path)
        return
    for fold, (train, test) in enumerate(stats.group_kfold([c["group"] for c in cases])):
        head = fit(x, y, train, epochs, fold, alternate)
        with torch.no_grad():
            prob = torch.cat([head(x[test[i : i + 8]].float()) for i in range(0, len(test), 8)])
            prob = (
                F.interpolate(prob, size=(GRID, GRID), mode="bilinear", align_corners=False)
                .sigmoid()
                .cpu()
                .numpy()[:, 0]
            )
        np.savez_compressed(
            output / f"fold{fold}.npz", prob=prob, ids=[cases[i]["id"] for i in test]
        )
        torch.save(head.cpu().state_dict(), output / f"head{fold}.pt")


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("root", type=Path)
    p.add_argument("output", type=Path)
    p.add_argument("--device", default="cpu")
    p.add_argument("--epochs", type=int, default=15)
    p.add_argument(
        "--full", action="store_true", help="Fit on all dev scans for external evaluation only"
    )
    p.add_argument("--augmented", type=Path)
    run(**vars(p.parse_args()))
