"""A small linear photo verifier on the local detector's frozen feature map."""

import numpy as np

from .geometry import GRID


def cells(box, size):
    """Return original-page cells inside a rotated crop, excluding the rim."""
    scale = GRID / max(size)
    x, y, bw, bh, t = box
    a = np.deg2rad(t)
    yy, xx = np.indices((GRID, GRID)) + 0.5
    valid = (xx < size[0] * scale) & (yy < size[1] * scale)
    dx, dy = xx - x * scale, yy - y * scale
    u = dx * np.cos(a) + dy * np.sin(a)
    v = dy * np.cos(a) - dx * np.sin(a)
    return valid & (abs(u) < 0.42 * bw * scale) & (abs(v) < 0.42 * bh * scale)


def pool(features, box, size):
    mask = cells(box, size)
    if mask.sum() < 4:
        return None
    samples = features[:, mask].astype(np.float32)
    return samples.mean(1)


def has_photo(weights, crops):
    """The threshold is a raw logit, not a calibrated probability."""
    return any(row is None or row @ weights[:-1] + weights[-1] >= 0.5 for row in crops)


def verify(weights, features, boxes, size):
    """Only veto an entire page. Keep tiny crops without reliable features."""
    crops = (pool(features, box, size) for box in boxes)
    return boxes if has_photo(weights, crops) else []
