"""Fit an album-held-out, class-balanced logistic classifier on crop descriptors."""

import numpy as np
import torch
from torch.nn.functional import binary_cross_entropy_with_logits

from benchmarks.hillclimb import stats


def fit(rows, labels, penalty=0.1):
    if set(np.unique(labels)) != {0, 1}:
        raise ValueError("Both photo and background examples are required")
    x = torch.as_tensor(rows, dtype=torch.float64)
    y = torch.as_tensor(labels, dtype=x.dtype)
    mean = x.mean(0)
    scale = x.std(0).clamp_min(0.01)
    x = (x - mean) / scale
    importance = torch.where(y > 0, 0.5 / y.sum(), 0.5 / (1 - y).sum())
    w = torch.zeros(x.shape[1], dtype=x.dtype, requires_grad=True)
    b = torch.zeros(1, dtype=x.dtype, requires_grad=True)
    opt = torch.optim.LBFGS([w, b], max_iter=60, line_search_fn="strong_wolfe")

    def closure():
        opt.zero_grad()
        loss = binary_cross_entropy_with_logits(x @ w + b, y, weight=importance, reduction="sum")
        loss = loss + penalty * w.square().sum()
        loss.backward()
        return loss

    opt.step(closure)
    # Fold normalization into the affine transform for NumPy-only inference.
    with torch.no_grad():
        coef = w / scale
        return torch.cat([coef, b - mean @ coef]).float().numpy()


def folds(dev, extra):
    """Preserve existing dev folds and hold out archive and cover siblings together."""
    groups = [c["group"] for c in dev]
    other = [c["group"] for c in extra]
    if set(groups) & set(other):
        raise ValueError("Overlapping collections")
    for (_, test), (_, held) in zip(
        stats.group_kfold(groups), stats.group_kfold(other), strict=True
    ):
        yield test + [len(dev) + i for i in held]
