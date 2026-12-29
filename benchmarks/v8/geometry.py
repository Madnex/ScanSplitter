"""Geometry for the experimental local photo-interior detector."""

import cv2
import numpy as np

SIDE = 640
GRID = SIDE // 8
INSET = 1.5  # cells per side, leaving a gap even for touching prints


def target(rectangles, size):
    scale = GRID / max(size)
    mask = np.zeros((GRID, GRID), np.uint8)
    yy, xx = np.indices(mask.shape)
    for x, y, w, h, angle in rectangles:
        inner = w * scale - 2 * INSET, h * scale - 2 * INSET
        if min(inner) <= 0:
            continue
        # Test cell centres, avoiding an extra pixel from polygon rasterization.
        theta = np.deg2rad(angle)
        dx, dy = xx + 0.5 - x * scale, yy + 0.5 - y * scale
        u = dx * np.cos(theta) + dy * np.sin(theta)
        v = dy * np.cos(theta) - dx * np.sin(theta)
        mask[(abs(u) <= inner[0] / 2) & (abs(v) <= inner[1] / 2)] = 1
    return mask


def proposals(probability, size, threshold=0.5):
    """Undo top-left padding and mask inset. Keep small prints for recall analysis."""
    scale = GRID / max(size)
    w, h = size
    mask = (probability >= threshold).astype(np.uint8)
    mask[round(h * scale) :] = 0
    mask[:, round(w * scale) :] = 0
    count, labels, stats, _ = cv2.connectedComponentsWithStats(mask)
    boxes = []
    for i in range(1, count):
        if stats[i, cv2.CC_STAT_AREA] < 12:
            continue
        y, x = np.where(labels == i)
        pts = np.column_stack((x, y)).astype(np.float32) + 0.5
        (_, _), _, angle = cv2.minAreaRect(pts)
        if min(angle % 90, 90 - angle % 90) < 3:
            angle = 0.0
        theta = np.deg2rad(angle)
        axes = np.array([[np.cos(theta), -np.sin(theta)], [np.sin(theta), np.cos(theta)]])
        lo, hi = np.quantile(pts @ axes, [0.01, 0.99], axis=0)
        centre = axes @ ((hi + lo) / 2)
        dims = hi - lo + 1 + 2 * INSET
        if max(dims) > 5 * min(dims):
            continue
        boxes.append([*(centre / scale), *(dims / scale), angle])
    return boxes


def interior_support(probability, box, size):
    """Mean predicted photo probability inside the same inset used for training."""
    interior = target([box], size).astype(bool)
    return float(probability[interior].mean()) if interior.any() else 0.0
