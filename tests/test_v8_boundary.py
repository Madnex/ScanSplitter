import numpy as np
import pytest

from scansplitter.detector_v8.boundary import RADIUS, move, offsets, profiles
from scansplitter.detector_v8.layout import grid_cells, recover


def test_move_respects_local_axes():
    box = [40, 50, 100, 200, 90]
    assert move(box, [0, 0, 0, 0]) == pytest.approx(box)
    assert move(box, [0, 40, 20, 0]) == pytest.approx([45, 55, 110, 210, 90])


def test_profiles_point_outwards_and_replicate_scan_edges():
    gray = np.zeros((300, 300), dtype=np.uint8)
    gray[50:250, 50:250] = 255
    strips = profiles(gray, [150, 150, 200, 200, 90])
    assert strips.shape == (4, 12, 2 * RADIUS + 1)
    assert np.allclose(strips[:, 0, 0], 1)
    assert np.allclose(strips[:, 0, -1], 0)
    assert not profiles(gray, [0, 0, 20, 20, 0]).any()


def test_offsets_ignore_ambiguous_and_subpixel_changes():
    logits = np.zeros((4, 2 * RADIUS + 1))
    logits[1, RADIUS + 2] = 100
    logits[2, RADIUS - 12] = 100
    logits[3, RADIUS + 17] = 100
    assert offsets(logits).tolist() == [0, 0, -12, 17]


def test_dense_grid_requires_evidence_and_excludes_padding():
    prob = np.zeros((80, 80))
    for x in range(4):
        for y in range(4):
            prob[10 * y : 10 * y + 5, 10 * x : 10 * x + 5] = 0.9
    prob[:5, :5] = 0
    assert len(grid_cells(prob, (800, 800))) == 15
    prob[:5, :5] = 0.3
    assert len(grid_cells(prob, (800, 800))) == 16
    assert not grid_cells(prob, (800, 180))
    prob[20:] = 0
    boxes = [[20, 30, 10, 10, 0]]
    assert recover(prob, np.zeros((80, 80)), boxes) is boxes
