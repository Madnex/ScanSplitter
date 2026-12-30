"""Geometry and rejection checks that do not require PyTorch or private scans."""

import cv2
import numpy as np
import pytest

from scansplitter.detector_v8.align import align
from scansplitter.detector_v8.geometry import target
from scansplitter.detector_v8.local import decode, select
from scansplitter.detector_v8.postprocess import filter_boxes, inner_oval, paired_windows


def test_angle_follows_shared_edges_and_stays_put_without_them():
    gray = np.full((480, 640), 230, np.float32)
    rect = [320, 240, 400, 260, 0]
    assert align(gray, rect) == rect
    corners = cv2.boxPoints(((320, 240), (400, 260), 3)).astype(np.int32)
    cv2.fillConvexPoly(gray, corners, 30)
    assert align(gray, rect)[4] == pytest.approx(3, abs=0.5)


def test_separate_blank_mount_and_keep_faded_single():
    gray = np.full((400, 600), 220, np.uint8)
    gray[80:320, 50:250] = 80
    gray[180:250, 100:200] = 170
    left = [150, 200, 200, 240, 0]
    right = [450, 200, 200, 240, 0]
    assert filter_boxes(gray, [left, right]) == [left]
    assert filter_boxes(gray, [right]) == [right]


def test_faint_window_needs_both_boundaries():
    gray = np.full((500, 800), 200, np.uint8)
    boxes = [[200, 250, 200, 300, 0], [600, 250, 110, 180, 0]]
    assert paired_windows(gray, boxes) == boxes
    gray[100:400, 500:700] = 180
    assert paired_windows(gray, boxes)[1] == [600, 250, 200, 300, 0]


def test_oval_window_excludes_mount_but_rectangle_stays_whole():
    gray = np.zeros((400, 400), np.uint8)
    box = [200, 200, 300, 360, 0]
    cv2.ellipse(gray, (200, 200), (95, 130), 0, 0, 360, 175, -1)
    assert inner_oval(gray, box) == pytest.approx([200, 200, 190, 260, 0], abs=2)
    cv2.rectangle(gray, (105, 70), (295, 330), 175, -1)
    assert inner_oval(gray, box) == box


def test_only_strong_small_components_survive():
    gray = np.zeros((800, 800), np.uint8)
    mask = target([[300, 300, 110, 110, 0]], (800, 800))
    assert len(select(mask, gray)) == 1
    assert not select(mask * 0.55, gray)


def test_decode_maps_working_pixels_back_to_original():
    gray = np.full((480, 640), 230, np.uint8)
    gray[120:360, 160:480] = 50
    size = 1280, 960
    box = [640, 480, 640, 480, 0]
    (result,) = decode(target([box], size), gray, size)
    assert result == pytest.approx(box, abs=6)


def test_tissue_requires_sharper_photos_elsewhere_on_the_spread():
    gray = np.full((480, 960), 210, np.float32)
    left = [150, 240, 200, 300, 0]
    middle = [480, 240, 200, 300, 0]
    for x, color in [(150, 110), (480, 20)]:
        gray[90:390, x - 100 : x + 100] = color
        gray[160:310, x - 60 : x + 60] = 180
    gray[:, :300] = cv2.GaussianBlur(gray[:, :300], (0, 0), 6)
    assert filter_boxes(gray, [left, middle]) == [middle]
    gray[:, 330:630] = gray[:, :300]
    assert filter_boxes(gray, [left, middle]) == [left, middle]


def test_bare_paper_cutout_and_rectangular_print():
    from scansplitter.detector_v8.postprocess import isolated_cutout

    gray = np.full((400, 400), 225, np.uint8)
    box = [200, 200, 300, 300, 0]
    pts = np.array([[200, 60], [340, 340], [60, 340]], np.int32)
    cv2.fillConvexPoly(gray, pts, 65)
    assert isolated_cutout(gray, box)
    gray[60:340, 60:340] = 65
    assert not isolated_cutout(gray, box)


@pytest.mark.parametrize("key", ["horizontal", "rotated", "tiny"])
def test_augmentation_is_repeatable_and_keeps_boxes_on_their_prints(key):
    from benchmarks.evaluate import as_rect
    from benchmarks.v8.augment import alternate
    from scansplitter.benchmark_metrics import rotated_iou

    original = np.zeros((480, 720, 3), np.uint8)
    box = [290, 210, 300, 150, 13]
    cv2.fillConvexPoly(original, cv2.boxPoints(as_rect(box)).astype(np.int32), (255, 255, 255))
    # A red channel marker distinguishes the print from the neutral padding.
    original[:, :, 0] = 0
    aug, boxes = alternate(original, [box], key, 640)
    second, again = alternate(original, [box], key, 640)
    assert np.array_equal(aug, second)
    assert boxes == again
    y, x = np.where(aug[:, :, 2].astype(float) - aug[:, :, 0] > 80)
    actual = cv2.minAreaRect(np.column_stack([x, y]).astype(np.float32))
    assert rotated_iou(actual, as_rect(boxes[0])) > 0.96
