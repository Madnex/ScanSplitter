"""A small linear photo verifier on the local detector's frozen feature map."""

import numpy as np

from benchmarks.v8.geometry import GRID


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


def training_regions(case):
    """Only use annotations and page geometry, independent of segmentation heads."""
    size = case["image_size"]
    rects = case["rectangles"]
    for b in rects:
        yield b, 1
    # Keep background windows away from even partially visible prints.
    occupied = np.zeros((GRID, GRID), bool)
    for x, y, bw, bh, a in rects:
        occupied |= cells([x, y, bw * 1.25, bh * 1.25, a], size)
    w, h = size
    for n in (1, 2, 3, 4):
        for i in range(n):
            for j in range(n):
                b = [(i + 0.5) * w / n, (j + 0.5) * h / n, w / n, h / n, 0.0]
                if not occupied.any() or not (cells(b, size) & occupied).any():
                    yield b, 0


def has_photo(weights, crops):
    """The threshold is a raw logit, not a calibrated probability."""
    return any(row is None or row @ weights[:-1] + weights[-1] >= 0.5 for row in crops)


def verify(weights, features, boxes, size):
    """Only veto an entire page. Keep tiny crops without reliable features."""
    crops = (pool(features, box, size) for box in boxes)
    return boxes if has_photo(weights, crops) else []
