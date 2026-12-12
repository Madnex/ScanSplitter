import cv2
import numpy as np

from scansplitter.benchmark_metrics import rotated_iou
from scansplitter.edge_snap import snap_rects


def _page(angle: float = 0.0) -> np.ndarray:
    """Gray page with a white-bordered print holding a darker photo (inner 380x260)."""
    canvas = np.full((600, 800, 3), 110, np.uint8)
    outer = cv2.boxPoints(((400, 300), (420, 300), angle)).astype(np.int32)
    cv2.fillPoly(canvas, [outer], (240, 240, 240))
    inner = cv2.boxPoints(((400, 300), (380, 260), angle)).astype(np.int32)
    cv2.fillPoly(canvas, [inner], (60, 90, 50))
    noise = np.random.default_rng(0).integers(0, 5, canvas.shape).astype(np.uint8)
    return canvas + noise


def _iou(rect, truth=(400, 300, 380, 260, 0.0)) -> float:
    def r(v):
        return ((v[0], v[1]), (v[2], v[3]), v[4])
    return rotated_iou(r(rect), r(truth))


def test_snaps_loose_box_inward_onto_the_photo_edge():
    # box includes the white border (outer print) on every side
    rects, info = snap_rects(_page(), [[400, 300, 420, 300, 0.0]])
    assert info["sides_moved"] == 4
    assert _iou(rects[0]) > 0.97


def test_snaps_rotated_box_and_keeps_angle():
    angle = 12.0
    rects, info = snap_rects(_page(angle), [[400, 300, 420, 300, angle]])
    assert rects[0][4] == angle
    assert _iou(rects[0], (400, 300, 380, 260, angle)) > 0.97


def test_box_already_on_edge_is_left_alone():
    start = [400.0, 300.0, 380.0, 260.0, 0.0]
    rects, info = snap_rects(_page(), [start])
    assert info["sides_moved"] == 0
    assert rects[0] == start


def test_no_edge_leaves_box_alone():
    flat = np.full((400, 600, 3), 128, np.uint8)
    flat += np.random.default_rng(1).integers(0, 3, flat.shape).astype(np.uint8)
    start = [300.0, 200.0, 300.0, 200.0, 5.0]
    rects, info = snap_rects(flat, [start])
    assert info["sides_moved"] == 0
    assert rects[0] == start
