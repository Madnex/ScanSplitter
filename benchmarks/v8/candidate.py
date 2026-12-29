"""Adapter for independent evaluation. Never score the full-dev head on dev."""

from functools import lru_cache
from pathlib import Path

import cv2
import numpy as np
import torch

from benchmarks.v8.inference import predict, restore
from benchmarks.v8.local import decode, grayscale
from scansplitter.detector import _v5_regions_from_rectangles


@lru_cache(maxsize=1)
def _load(directory):
    torch.set_num_threads(6)
    return restore(directory / "encoder.pt", directory / "full.pt")


def detect(
    image, *, directory, version=None, min_area_ratio=0.0, max_area_ratio=1.0, archive_filter=False
):
    """Run one scan from a trusted local experiment directory."""
    net, head = _load(Path(directory))
    bgr = cv2.cvtColor(np.asarray(image.convert("RGB")), cv2.COLOR_RGB2BGR)
    prob = predict(net, head, bgr)
    boxes = decode(prob, grayscale(bgr), image.size, archive_filter=archive_filter)
    rects = [((x, y), (w, h), a) for x, y, w, h, a in boxes]
    return _v5_regions_from_rectangles(rects, image.size, min_area_ratio, max_area_ratio, 0)
