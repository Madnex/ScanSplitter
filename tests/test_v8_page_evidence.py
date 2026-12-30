"""Image-only regression cases for the experimental local page checks."""

import cv2
import numpy as np
import pytest

from scansplitter.detector_v8 import page_evidence as pe
from scansplitter.detector_v8.geometry import target


def test_reject_flat_scan_and_weak_logo_but_keep_small_clear_print():
    gray = np.full((800, 800), 110, np.uint8)
    boxes = [[400, 400, 120, 120, 0]]
    mask = target(boxes, (800, 800)).astype(np.float32)
    assert pe.empty_page(gray, mask, boxes)
    gray[340:460, 340:460] = 235
    assert pe.empty_page(gray, mask * 0.75, boxes)
    assert not pe.empty_page(gray, mask, boxes)


def test_dark_cover_with_bright_frame_needs_texture_and_mask_support():
    gray = np.full((500, 500), 20, np.uint8)
    gray[40:240, 80:420] = 225
    gray[50:230, 90:410] = 30
    original = [[250, 360, 100, 100, 0]]
    mask = np.full((80, 80), 0.5, np.float32)
    assert pe.framed(gray, mask, original) == original
    gray[50:230, 90:410] = np.random.default_rng(42).integers(12, 48, (180, 320), dtype=np.uint8)
    assert pe.framed(gray, mask * 0, original) == original
    assert len(pe.framed(gray, mask, original)) == 2


def test_ellipse_requires_a_sharp_boundary():
    gray = np.full((500, 500), 230, np.uint8)
    cv2.ellipse(gray, (250, 250), (80, 140), 0, 0, 360, 60, -1)
    original = [250, 250, 220, 340, 0]
    assert pe.oval(gray, original)[:4] == pytest.approx([250, 250, 160, 280], abs=4)
    blurred = cv2.GaussianBlur(gray, (0, 0), 30)
    assert pe.oval(blurred, original) == original


def test_only_weak_edge_boxes_disagreeing_with_neighbors_are_removed():
    others = [[100, 100, 110, 80, 40], [200, 200, 100, 90, 42], [300, 300, 120, 85, 41]]
    outside = [10, 20, 45, 50, 0]
    assert pe.edge_outlier(outside, others, (400, 400), lambda b: 0.55)
    assert not pe.edge_outlier(outside, others, (400, 400), lambda b: 0.99)
    assert not pe.edge_outlier([45, 50, 45, 50, 0], others, (400, 400), lambda b: 0.55)


def test_overlap_is_fraction_of_smaller_box():
    box = [100, 100, 50, 100, 30]
    assert pe.overlap(box, [100, 100, 200, 200, 0]) == pytest.approx(1)
    assert pe.overlap(box, [350, 350, 100, 100, 0]) == 0


def test_recover_aligned_print_only_with_visible_image_evidence():
    gray = np.full((800, 800), 200, np.uint8)
    anchors = [[x, y, 150, 150, 0] for x in (100, 350) for y in (100, 350)]
    extra = [600, 350, 150, 150, 0]
    mask = target(anchors, (800, 800)) * 0.8 + target([extra], (800, 800)) * 0.4
    for x, y, *_ in anchors:
        gray[y - 75 : y + 75, x - 75 : x + 75] = np.tile(np.arange(150, dtype=np.uint8), (150, 1))
    assert pe.recover(gray, mask, anchors) == anchors
    gray[275:425, 525:675] = np.tile(np.arange(150, dtype=np.uint8), (150, 1))
    recovered = pe.recover(gray, mask, anchors)
    assert len(recovered) == 5
    assert pe.overlap(recovered[-1], extra) > 0.95
    assert len(anchors) == 4
