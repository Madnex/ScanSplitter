"""The packaged v8 detector: app wiring, bundled heads and page pipeline."""

import numpy as np
import pytest
from PIL import Image

from scansplitter import detector_v8, models
from scansplitter.detection import detect_regions
from scansplitter.detector_v8 import _HERE, _detect_boxes, detect_photos_v8
from scansplitter.projects import DETECTION_MODES
from scansplitter.validation import validate_settings


def scan(rectangles, size=(1200, 900)):
    """A light album page with textured dark prints."""
    page = np.full((size[1], size[0], 3), 225, np.uint8)
    rng = np.random.default_rng(1)
    for x, y, w, h in rectangles:
        page[y : y + h, x : x + w] = rng.integers(20, 150, (h, w, 3), np.uint8)
    return page


class FakeNetworks:
    """Marks the known prints in the mask and accepts every region."""

    page_weights = np.array([1.0, 0.0], np.float32)
    crop_weights = np.array([1.0, 0.0], np.float32)

    def __init__(self, rectangles, size=(1200, 900), photo=5.0):
        from scansplitter.detector_v8.geometry import target

        boxes = [[x + w / 2, y + h / 2, w, h, 0.0] for x, y, w, h in rectangles]
        self._mask = target(boxes, size).astype(np.float32) * 0.98 + 0.01
        self._photo = photo

    def features(self, canvas):
        assert canvas.shape == (1120, 1120, 3)
        return np.full((1, 1, 80, 80), self._photo, np.float32)

    def mask(self, features):
        return self._mask

    def boundary(self, profiles):
        logits = np.zeros((len(profiles), 1, profiles.shape[-1]), np.float32)
        logits[..., profiles.shape[-1] // 2] = 20
        return logits

    def embed(self, patches):
        return np.full((len(patches), 1), self._photo, np.float32)


PRINTS = [(100, 120, 400, 300), (650, 420, 420, 320)]


def test_pipeline_returns_prints_in_scan_pixels(monkeypatch):
    monkeypatch.setattr(detector_v8, "_networks", lambda: FakeNetworks(PRINTS))
    regions = detect_photos_v8(Image.fromarray(scan(PRINTS)))
    assert len(regions) == 2
    for region, (x, y, w, h) in zip(sorted(regions, key=lambda r: r.x), PRINTS, strict=True):
        assert region.center == pytest.approx((x + w / 2, y + h / 2), abs=8)
        assert region.size == pytest.approx((w, h), abs=12)


def test_area_limits_apply(monkeypatch):
    monkeypatch.setattr(detector_v8, "_networks", lambda: FakeNetworks(PRINTS))
    page = Image.fromarray(scan(PRINTS))
    assert detect_photos_v8(page, min_area_ratio=0.5) == []


def test_page_without_photo_evidence_is_empty():
    bgr = scan(PRINTS)
    assert _detect_boxes(FakeNetworks(PRINTS, photo=-5.0), bgr) == []
    assert _detect_boxes(FakeNetworks([]), scan([])) == []


def test_mode_is_registered_everywhere(monkeypatch):
    monkeypatch.setattr("scansplitter.detection.detect_photos_v8", lambda *a, **k: ["ok"])
    assert detect_regions(None, "scansplitterv8") == ["ok"]
    assert "scansplitterv8" in DETECTION_MODES
    assert validate_settings({"detection_mode": "scansplitterv8"})
    spec = models._MODEL_SPECS["v8_encoder"]
    assert len(spec["sha256"]) == 64


def test_bundled_heads_match_the_encoder_layout():
    import onnxruntime

    providers = ["CPUExecutionProvider"]
    mask = onnxruntime.InferenceSession(str(_HERE / "photo_mask.onnx"), providers=providers)
    out = mask.run(None, {"features": np.zeros((1, 1152, 80, 80), np.float32)})[0]
    assert out.shape == (1, 1, 80, 80)
    boundary = onnxruntime.InferenceSession(str(_HERE / "boundary.onnx"), providers=providers)
    # One print uses a narrow search window, several prints a wide one.
    for sides, length in ((4, 177), (12, 441)):
        x = np.zeros((sides, 12, length), np.float32)
        assert boundary.run(None, {"profiles": x})[0].shape == (sides, 1, length)
    with np.load(_HERE / "weights.npz", allow_pickle=False) as data:
        assert data["page"].shape == data["crop"].shape == (1153,)
        assert data["resample_page"].shape == (80, 37)
        assert data["resample_crop"].shape == (10, 37)
