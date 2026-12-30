import numpy as np
import pytest

from benchmarks.v8 import crops


def test_patch_follows_rotated_axes_and_converts_bgr():
    image = np.zeros((100, 100, 3), np.uint8)
    image[50:, :, 0] = 255
    rgb = crops.patch(image, [50, 50, 80, 40, 90])
    assert rgb.shape == (140, 140, 3)
    assert np.all(rgb[:, 90:] == [0, 0, 255])
    assert not rgb[:, :50].any()


def test_proposals_find_isolated_small_object_once_and_exclude_known_boxes():
    image = np.full((640, 640, 3), 200, np.uint8)
    image[120:180, 200:250] = 40
    boxes = crops.proposals(image, [])
    assert len(boxes) == 1
    assert boxes[0][:4] == pytest.approx([225, 150, 50, 60], abs=5)
    assert crops.proposals(image, boxes) == []


def test_crop_veto_protects_pairs_and_requires_an_anchor():
    boxes = [[10, 20, 20, 30, 0], [40, 20, 20, 30, 0], [75, 20, 20, 30, 25]]
    assert crops.select(boxes[:2], [], [4, -3], [3, -1]) == boxes[:2]
    assert crops.select(boxes, [], [1, -3, -3], [3, -1, 1]) == boxes
    assert crops.select(boxes, [], [4, -3, -3], [3, -1, 1]) == boxes[:1]
    assert crops.select(boxes, [], [4, -3, -3], [3, 1, None]) == boxes


def test_recovery_requires_positive_context_and_strong_crop():
    boxes = [[10, 20, 20, 30, 0]]
    extra = [[50, 20, 10, 10, 0]]
    for zoom, context in [(3, None), (3, -1), (1, 3)]:
        assert crops.select(boxes, extra, [4, zoom], [3, context]) == boxes
    assert crops.select(boxes, extra, [4, 3], [3, 1]) == boxes + extra


def test_empty_and_dense_pages_bypass_recovery():
    for boxes in ([], [[20, 30, 10, 10, 0]] * 11):
        assert crops.adjust(None, None, None, None, None, boxes) is boxes
