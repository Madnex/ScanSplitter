"""Decode the predicted photo mask into refined print rectangles."""

import cv2
import numpy as np

from ..detector_v7 import _tighten_rect
from ..edge_snap import SnapConfig, snap_rect
from .align import align
from .geometry import interior_support, proposals
from .postprocess import evidence, filter_boxes, inner_oval, paired_windows

INPUT_SIDE = 1120


def prepare(image):
    """Fit a BGR scan into the top left of the square RGB encoder input."""
    h, w = image.shape[:2]
    s = INPUT_SIDE / max(w, h)
    canvas = np.full((INPUT_SIDE, INPUT_SIDE, 3), 128, np.uint8)
    small = cv2.resize(image, (round(w * s), round(h * s)), interpolation=cv2.INTER_AREA)
    canvas[: small.shape[0], : small.shape[1]] = small[:, :, ::-1]
    return canvas


def grayscale(image):
    s = min(1.0, 1600 / max(image.shape[:2]))
    small = cv2.resize(image, None, fx=s, fy=s, interpolation=cv2.INTER_AREA)
    return cv2.cvtColor(small, cv2.COLOR_BGR2GRAY)


def select(prob, gray):
    boxes = proposals(prob, gray.shape[::-1])
    selected = []
    for box in boxes:
        ratio = box[2] * box[3] / gray.size
        support = interior_support(prob, box, gray.shape[::-1])
        if ratio < 0.025 and support < 0.68 and len(boxes) < 12:
            continue
        if ratio > 0.25 and support < 0.54:
            continue
        if ratio < 0.055 and support < 0.62:
            continue
        selected.append(box)
    return selected


def refine(gray, boxes):
    cfg = SnapConfig(
        allow_outward=True,
        search_frac=0.10,
        min_strength=9,
        percentile=40,
        cur_ratio=1.05,
        span=0.7,
    )
    out = []
    gray = gray.astype(np.float32)
    for box in boxes:
        snapped, _, _ = snap_rect(gray, tuple(align(gray, box)), 1.0, cfg)
        x, y, w, h, a = snapped
        ctr, dims, angle = _tighten_rect(gray, ((x, y), (w, h), a), 1.0)
        out.append([*ctr, *dims, angle])
    return paired_windows(gray, out)


def decode(prob, gray, size, *, archive_filter=False):
    candidates = select(prob, gray)
    if archive_filter and len(candidates) == 1:
        # A textured cover can produce a single weak, low-contrast mask.
        only = candidates[0]
        if interior_support(prob, only, gray.shape[::-1]) < 0.60:
            _, contrast, edge = evidence(gray, only)
            if contrast < 80 and edge < 30:
                return []
    boxes = filter_boxes(gray, refine(gray, candidates), protect_contrast=archive_filter)
    scale = max(size) / max(gray.shape)
    result = []
    for box in boxes:
        x, y, w, h, a = inner_oval(gray, box)
        result.append([x * scale, y * scale, w * scale, h * scale, a])
    return result
