"""Dev-only five-fold transfer learning pilot. See README for optional dependencies."""

import argparse
import time
from pathlib import Path

import cv2
import numpy as np
import torch
from torch import nn
from torch.nn import functional as F
from torchvision.models import MobileNet_V3_Small_Weights, mobilenet_v3_small

from benchmarks.hillclimb import manifest, stats
from scansplitter.detector_v8.geometry import GRID, SIDE, target


def prepare(image):
    h, w = image.shape[:2]
    scale = SIDE / max(h, w)
    canvas = np.full((SIDE, SIDE, 3), 128, np.uint8)
    small = cv2.resize(image, (round(w * scale), round(h * scale)), interpolation=cv2.INTER_AREA)
    canvas[: small.shape[0], : small.shape[1]] = small[:, :, ::-1]
    return canvas, (w, h)


def backbone():
    weights = MobileNet_V3_Small_Weights.IMAGENET1K_V1
    return mobilenet_v3_small(weights=weights).features[:12].eval().requires_grad_(False)


def features(net, images):
    x = images.permute(0, 3, 1, 2).float() / 255
    x = (x - x.new_tensor([0.485, 0.456, 0.406])[None, :, None, None]) / x.new_tensor(
        [0.229, 0.224, 0.225]
    )[None, :, None, None]
    levels = []
    for i, block in enumerate(net):
        x = block(x)
        if i in (3, 6, 8, 11):
            levels.append(F.interpolate(x, size=(GRID, GRID), mode="bilinear", align_corners=False))
    return torch.cat(levels, dim=1)


def decoder(channels):
    return nn.Sequential(
        nn.BatchNorm2d(channels),
        nn.Conv2d(channels, 32, 1),
        nn.BatchNorm2d(32),
        nn.ReLU(),
        nn.Dropout2d(0.15),
        nn.Conv2d(32, 24, 3, padding=1),
        nn.BatchNorm2d(24),
        nn.ReLU(),
        nn.Conv2d(24, 1, 1),
    )


def fit(x, y, train, epochs, seed, alternate=None):
    torch.manual_seed(seed)
    head = decoder(x.shape[1]).to(x.device)
    opt = torch.optim.AdamW(head.parameters(), lr=0.004)
    rng = np.random.default_rng(seed)
    for _ in range(epochs):
        order = rng.permutation(train)
        losses = []
        for start in range(0, len(order), 16):
            idx = torch.tensor(order[start : start + 16], device=x.device)
            inputs, labels = x.index_select(0, idx), y.index_select(0, idx)
            if alternate is not None:
                # The same training indices select both views. Never mix in test albums.
                ax, ay = alternate
                use = torch.rand((len(idx), 1, 1, 1), device=x.device) < 0.5
                inputs = torch.where(use, ax.index_select(0, idx), inputs)
                labels = torch.where(use, ay.index_select(0, idx), labels)
            logits = head(inputs.float())
            loss = F.binary_cross_entropy_with_logits(logits, labels)
            opt.zero_grad()
            loss.backward()
            opt.step()
            losses.append(loss.detach())
    print("final loss", torch.stack(losses).mean().item(), flush=True)
    return head.eval()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path)
    parser.add_argument("--epochs", type=int, default=15)
    parser.add_argument("--device", default="cpu", choices=("cpu", "mps"))
    args = parser.parse_args()
    if args.epochs < 1:
        parser.error("--epochs must be positive")
    args.output.mkdir(parents=True, exist_ok=False)
    cases = manifest.cases_for_tier(manifest.load(), "dev")
    folds = stats.group_kfold([c["group"] for c in cases])
    cv2.setNumThreads(1)
    net = backbone().to(args.device)
    data, masks = [], []
    start = time.perf_counter()
    for i in range(0, len(cases), 8):
        batch = []
        for case in cases[i : i + 8]:
            canvas, size = prepare(
                cv2.imread(case["image"], cv2.IMREAD_COLOR | cv2.IMREAD_IGNORE_ORIENTATION)
            )
            batch.append(canvas)
            masks.append(target(case["rectangles"], size))
        data.append(features(net, torch.tensor(np.stack(batch), device=args.device)))
    x = torch.cat(data)
    del data
    y = torch.tensor(np.stack(masks), device=args.device).float().unsqueeze(1)
    print("features ready", time.perf_counter() - start, flush=True)
    for fold, (train, test) in enumerate(folds):
        head = fit(x, y, train, args.epochs, fold)
        torch.save(
            {
                "head": head.cpu().state_dict(),
                "channels": x.shape[1],
                "train_ids": [cases[j]["id"] for j in train],
                "test_ids": [cases[j]["id"] for j in test],
                "epochs": args.epochs,
            },
            args.output / f"head{fold}.pt",
        )
        print("fold", fold, "elapsed", time.perf_counter() - start, flush=True)


if __name__ == "__main__":
    main()
