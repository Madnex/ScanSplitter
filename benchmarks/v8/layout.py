"""Recover small, regularly spaced prints from repeated mask components."""

import cv2
import numpy as np

from benchmarks.v8.geometry import GRID, INSET
from benchmarks.v8.local import refine


def axis_modes(values, weights, extent):
    candidates = []
    tolerance = max(1.0, 0.18 * extent)
    for x in values:
        close = np.abs(values - x) <= tolerance
        if close.sum() >= 3:
            candidates.append((weights[close].sum(), np.median(values[close])))
    modes = []
    for _, x in sorted(candidates, reverse=True):
        if all(abs(y - x) > 0.75 * extent for y in modes):
            modes.append(x)
    return np.array(sorted(modes))


def grid_cells(prob, size):
    scale = GRID / max(size)
    mask = (prob > 0.75).astype(np.uint8)
    mask[round(size[1] * scale) :] = 0
    mask[:, round(size[0] * scale) :] = 0
    _, _, stats, points = cv2.connectedComponentsWithStats(mask, connectivity=4)
    small = (stats[:, 4] >= 3) & (stats[:, 2:4].max(1) <= 10)
    small[0] = False
    if small.sum() < 10:
        return []
    pts = points[small] + 0.5
    wh = np.median(stats[small, 2:4], axis=0) + 2 * INSET
    axes = [axis_modes(pts[:, i], stats[small, 4], wh[i]) for i in range(2)]
    if min(map(len, axes)) < 3:
        return []
    pitch = np.array([np.percentile(np.diff(axis), 25) for axis in axes])
    if np.any(pitch > wh * 1.65):
        return []
    w, h = np.minimum(wh, pitch * 0.94)
    cells = []
    strong = 0
    for x in axes[0]:
        for y in axes[1]:
            if np.any(np.max(abs(pts - [x, y]) / wh, axis=1) < 0.25):
                strong += 1
            r = max(1, int(w / 4))
            s = max(1, int(h / 4))
            peak = prob[
                max(0, int(y) - s) : int(y) + s + 1, max(0, int(x) - r) : int(x) + r + 1
            ].max()
            if peak > 0.15:
                cells.append([x / scale, y / scale, w / scale, h / scale, 0.0])
    if strong < 0.80 * len(axes[0]) * len(axes[1]):
        return []
    return cells


def recover(prob, gray, boxes):
    grid = grid_cells(prob, gray.shape[::-1])
    if not grid:
        return boxes

    def in_grid(box):
        x, y, w, h, _ = box
        return any(abs(x - cx) < bw * 0.6 and abs(y - cy) < bh * 0.6 for cx, cy, bw, bh, _ in grid)

    return [b for b in boxes if not in_grid(b)] + refine(gray, grid)
