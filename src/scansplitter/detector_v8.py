"""Adapt image-splitter's refined corners to ScanSplitter's editable photo boxes."""

import cv2
import numpy as np
from PIL import Image

from ._image_splitter_detection import background, find_quads, quad_area, refine_quad
from .detector import DetectedRegion, _v5_regions_from_rectangles


def detect_photos_v8(
    image: Image.Image,
    min_area_ratio: float = 0.02,
    max_area_ratio: float = 0.80,
) -> list[DetectedRegion]:
    """Detect each photo against the scan background and preserve its tilt."""
    rgb = np.asarray(image.convert("RGB"))
    if min(rgb.shape[:2]) < 3:
        return []

    candidates = find_quads(rgb, min_area_ratio)
    if not candidates:
        return []

    colour, threshold = background(rgb)
    rectangles = []
    for quad in candidates:
        refined = refine_quad(rgb, quad, colour, threshold)
        if not cv2.isContourConvex(refined) or quad_area(refined) <= 0:
            refined = quad
        rectangles.append(cv2.minAreaRect(refined))

    return _v5_regions_from_rectangles(
        rectangles, image.size, min_area_ratio, max_area_ratio, net_adjust=0
    )
