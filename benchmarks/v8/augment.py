"""A deterministic alternate view of each dev scan, preserving album membership."""

import hashlib

import cv2
import numpy as np


def alternate(image, rectangles, key, side):
    seed = int.from_bytes(hashlib.sha256(key.encode()).digest()[:8], "little")
    rng = np.random.default_rng(seed)
    h, w = image.shape[:2]
    angle = rng.choice([0, 90, 180, 270]) + rng.uniform(-5, 5)
    rotation = cv2.getRotationMatrix2D((w / 2, h / 2), float(angle), 1)
    extent = np.abs(rotation[:, :2]) @ [w, h]
    scale = rng.uniform(0.72, 0.98) * side / max(extent)
    rotation[:, :2] *= scale
    offset = (side - extent * scale) * rng.random(2)
    rotation[:, 2] = offset + extent * (scale / 2) - rotation[:, :2] @ [w / 2, h / 2]
    # Resample the page first to avoid aliasing high-resolution negatives.
    small = cv2.resize(
        image, (max(1, round(w * scale)), max(1, round(h * scale))), interpolation=cv2.INTER_AREA
    )
    transform = rotation.copy()
    transform[:, :2] /= scale
    fill = int(rng.integers(40, 230))
    canvas = cv2.warpAffine(small, transform, (side, side), borderValue=(fill,) * 3)
    canvas = np.clip(
        canvas.astype(np.float32) * rng.uniform(0.72, 1.12) + rng.uniform(-12, 30), 0, 255
    ).astype(np.uint8)
    boxes = []
    for x, y, bw, bh, a in rectangles:
        cx, cy = rotation @ [x, y, 1]
        boxes.append([cx, cy, bw * scale, bh * scale, a - angle])
    return canvas, boxes
