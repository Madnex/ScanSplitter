"""Refine each side independently using a learned profile of the print boundary."""

import cv2
import numpy as np

RADIUS = 48
STEP = 1 / 400


def profiles(gray, box, radius=RADIUS):
    """Sample strips from photo to background, regardless of rotation or side."""
    x, y, w, h, angle = box
    a = np.deg2rad(angle)
    u = np.array([np.cos(a), np.sin(a)])
    v = np.array([-u[1], u[0]])
    along = np.linspace(-0.42, 0.42, 128)
    across = np.arange(-radius, radius + 1) * STEP + 0.5
    patches = []
    for normal, tangent, width, length in (
        (-u, v, w, h),
        (u, v, w, h),
        (-v, u, h, w),
        (v, u, h, w),
    ):
        points = (
            np.array([x, y])
            + along[:, None, None] * length * tangent
            + across[:, None] * width * normal
        )
        patches.append(
            cv2.remap(
                gray, points.astype("f"), None, cv2.INTER_LINEAR, borderMode=cv2.BORDER_REPLICATE
            )
        )
    patch = np.stack(patches).astype("f") / 255
    mean = patch.mean(1)
    chunks = patch.reshape(4, 16, 8, -1).mean(2)
    channels = [mean, patch.std(1), chunks.std(1), np.abs(np.diff(patch, axis=1)).mean(1)]
    for d in (1, 3):
        diff = np.roll(patch, -d, axis=2) - np.roll(patch, d, axis=2)
        diff[:, :, :d] = 0
        diff[:, :, -d:] = 0
        channels.extend(
            [
                diff.mean(1),
                np.abs(diff).mean(1),
                diff.std(1),
                np.abs(diff.reshape(4, 16, 8, -1).mean(2)).mean(1),
            ]
        )
    return np.stack(channels, axis=1)


def move(box, offsets):
    """Apply signed outward moves in grid units and recenter a rotated rectangle."""
    x, y, w, h, angle = box
    left, right, top, bottom = np.asarray(offsets) * STEP
    dx, dy = (right - left) * w / 2, (bottom - top) * h / 2
    a = np.deg2rad(angle)
    return [
        x + dx * np.cos(a) - dy * np.sin(a),
        y + dy * np.cos(a) + dx * np.sin(a),
        w * (1 + left + right),
        h * (1 + top + bottom),
        angle,
    ]


def offsets(logits, *, dead_zone=2):
    """Posterior median with a small preference for the existing edge."""
    x = np.arange(-RADIUS, RADIUS + 1)
    scores = logits - 0.03 * np.abs(x)
    weights = np.exp(scores - scores.max(-1, keepdims=True))
    median = x[(weights.cumsum(-1) >= 0.5 * weights.sum(-1, keepdims=True)).argmax(-1)]
    return np.where(abs(median) > dead_zone, median, 0)
