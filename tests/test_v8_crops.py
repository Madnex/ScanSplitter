import numpy as np
import pytest

from scansplitter.detector_v8 import crops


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


def test_semantic_islands_need_contrast_and_clearance():
    image = np.full((800, 800, 3), 200, np.uint8)
    heat = np.full((80, 80), -2.0, np.float32)
    heat[30:36, 20:24] = 3
    assert crops.semantic(image, heat, []) == []
    image[300:360, 200:240] = 30
    found = crops.semantic(image, heat, [])
    assert len(found) == 1
    assert found[0] == pytest.approx([220, 330, 47.5, 67.5, 0])
    assert crops.semantic(image, heat, found) == []


def test_semantic_search_excludes_padding_and_larger_prints():
    image = np.full((600, 800, 3), 200, np.uint8)
    image[200:400, 300:500] = 20
    heat = np.full((80, 80), -2.0, np.float32)
    heat[20:40, 30:50] = 3
    heat[65:72, 40:47] = 3
    assert crops.semantic(image, heat, []) == []
