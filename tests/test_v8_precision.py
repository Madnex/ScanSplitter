import numpy as np
import pytest

from scansplitter.detector_v8.precision import CONTEXT, WIDE, refine


def peaks(boxes, side=1, shift=80, strength=20):
    center = WIDE + CONTEXT
    scores = np.zeros((len(boxes), 4, 2 * center + 1))
    scores[:, :, center] = 10
    scores[0, side, center + shift] = strength
    return refine(boxes, scores)


def test_rotated_repair_uses_peer_in_other_orientation():
    boxes = [[100, 100, 100, 150, 90], [400, 110, 150, 120, 0]]
    assert peaks(boxes)[0] == pytest.approx([100, 110, 120, 150, 90])
    assert peaks(boxes, strength=9)[0] == pytest.approx(boxes[0])


@pytest.mark.parametrize(
    "peer",
    [
        [100, 350, 120, 150, 0],  # breaks column alignment
        [210, 100, 120, 150, 0],  # expands into another print
        [400, 100, 120, 200, 0],  # different height
        [400, 100, 180, 150, 0],  # unsupported width
    ],
)
def test_wide_repair_requires_compatible_layout(peer):
    boxes = [[100, 100, 100, 150, 0], peer]
    np.testing.assert_allclose(peaks(boxes), boxes)


def test_single_photo_accepts_small_correction_only():
    boxes = [[100, 100, 100, 150, 0]]
    np.testing.assert_allclose(peaks(boxes), boxes)
    assert peaks(boxes, shift=2)[0] == pytest.approx([100.25, 100, 100.5, 150, 0])
