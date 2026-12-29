"""Estimate a print's orientation from shared straight edges around its perimeter."""

import cv2
import numpy as np

from scansplitter.edge_snap import _patch


def align(gray, box):
    x, y, w, h, angle = box
    margin = 36
    patch = _patch(gray, *box, margin)
    angles = np.arange(-5, 5.01, 0.25, dtype=np.float32)
    slopes = np.tan(np.deg2rad(angles))
    scores = []
    for strip, sign in ((patch, -1), (patch[:, ::-1], 1), (patch.T, 1), (patch.T[:, ::-1], -1)):
        span = len(strip) - 2 * margin
        rows = np.linspace(-0.37 * span, 0.37 * span, 48, dtype=np.float32)
        band = max(2, min(24, int(0.07 * np.sqrt(w * h))))
        cols = np.arange(-band, band + 1, dtype=np.float32)
        grid = margin + cols + sign * slopes[:, None, None] * rows[None, :, None]
        yy = np.broadcast_to(rows[:, None] + len(strip) / 2, grid.shape)
        sample = cv2.remap(
            strip, grid.reshape(-1, len(cols)), yy.reshape(-1, len(cols)), cv2.INTER_LINEAR
        ).reshape(grid.shape)
        gradients = sample[:, :, 2:] - sample[:, :, :-2]
        # Clipped votes prevent a short high-contrast feature dominating a side.
        energy = np.abs(np.clip(gradients, -50, 50).mean(axis=1))
        scores.append((energy * np.exp(-0.6 * (cols[1:-1] / band) ** 2)).max(axis=1))
    score = np.sum(scores, axis=0)
    centre = len(score) // 2
    best = np.argmax(score - 1.5 * np.abs(angles))
    if score[best] > score[centre] + 5 and score[best] > 35:
        return [x, y, w, h, angle + float(angles[best])]
    return box
