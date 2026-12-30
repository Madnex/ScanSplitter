"""Model-independent checks for the dev-only detector pilot."""

import numpy as np
import pytest

from benchmarks.evaluate import as_rect
from scansplitter.benchmark_metrics import rotated_iou
from scansplitter.detector_v8.geometry import GRID, proposals, target


@pytest.mark.parametrize("size", [(800, 500), (500, 800)])
@pytest.mark.parametrize("angle", [0, -17, 26, 90])
def test_mask_round_trip(size, angle):
    box = [230, 215, 300, 200, angle]
    (result,) = proposals(target([box], size), size)
    assert rotated_iou(as_rect(box), as_rect(result)) > 0.90


def test_touching_prints_have_separate_components():
    boxes = [[200, 200, 300, 200, 0], [500, 200, 300, 200, 0]]
    size = 800, 500
    result = proposals(target(boxes, size), size)
    assert len(result) == 2
    assert sorted(b[0] for b in result) == pytest.approx([200, 500])


def test_ignore_padding_and_specks():
    prob = np.zeros((GRID, GRID))
    prob[GRID // 2 :] = 1
    prob[1:3, 2:4] = 1
    assert proposals(prob, (800, 400)) == []


def test_support_penalizes_background_in_a_merged_box():
    from scansplitter.detector_v8.geometry import interior_support

    size = 800, 600
    print_box = [200, 200, 200, 200, 0]
    prob = target([print_box], size)
    assert interior_support(prob, print_box, size) == 1
    assert interior_support(prob, [350, 200, 500, 200, 0], size) < 0.5
    assert interior_support(prob, [200, 200, 5, 5, 0], size) == 0
