"""Photo and background windows for training the page and crop verifiers."""

import numpy as np

from scansplitter.detector_v8.geometry import GRID
from scansplitter.detector_v8.verifier import cells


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
