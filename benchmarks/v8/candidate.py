"""Adapter for independent evaluation. Never score the full-dev head on dev."""

from functools import lru_cache
from pathlib import Path

import cv2
import numpy as np
import torch

from benchmarks.v8 import layout, page_evidence, train_boundary
from benchmarks.v8.inference import predict, restore
from benchmarks.v8.local import decode, grayscale
from scansplitter.detector import _v5_regions_from_rectangles


@lru_cache(maxsize=1)
def _load(directory):
    torch.set_num_threads(6)
    return restore(directory / "encoder.pt", directory / "full.pt")


_edge = lru_cache(maxsize=1)(train_boundary.restore)


def decode_page(prob, gray, edge, *, archive_filter=True, enhanced=False):
    boxes = decode(prob, gray, gray.shape[::-1], archive_filter=archive_filter)
    if edge is None:
        if enhanced:
            raise ValueError("Page evidence requires a boundary model")
        return boxes
    boxes = layout.recover(prob, gray, boxes)
    if enhanced:
        if page_evidence.empty_page(gray, prob, boxes):
            return []
        boxes = page_evidence.recover(gray, prob, boxes)
    boxes = train_boundary.adjust(edge, gray, boxes)
    return [page_evidence.oval(gray, b) for b in boxes] if enhanced else boxes


def detect(
    image,
    *,
    directory,
    version=None,
    min_area_ratio=0.0,
    max_area_ratio=1.0,
    archive_filter=False,
    boundary_directory=None,
    enhanced=False,
):
    """Run one scan from a trusted local experiment directory."""
    net, head = _load(Path(directory))
    bgr = cv2.cvtColor(np.asarray(image.convert("RGB")), cv2.COLOR_RGB2BGR)
    prob = predict(net, head, bgr)
    gray = grayscale(bgr)
    edge = _edge(Path(boundary_directory) / "edge5.pt") if boundary_directory else None
    boxes = decode_page(prob, gray, edge, archive_filter=archive_filter, enhanced=enhanced)
    scale = max(image.size) / max(gray.shape)
    boxes = [[x * scale, y * scale, w * scale, h * scale, a] for x, y, w, h, a in boxes]
    rects = [((x, y), (w, h), a) for x, y, w, h, a in boxes]
    return _v5_regions_from_rectangles(rects, image.size, min_area_ratio, max_area_ratio, 0)
