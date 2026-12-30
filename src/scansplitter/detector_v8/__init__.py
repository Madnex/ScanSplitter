"""Local photo detector v8: frozen DINOv2 features with small trained heads.

The encoder (public DINOv2 ViT-S/14) is downloaded once. The heads trained for
ScanSplitter ship with the package. Everything runs on the CPU through ONNX
Runtime. Training and evaluation live in ``benchmarks/v8``; spec:
``docs/specs/detector-v8.md``.
"""

import threading
from functools import lru_cache
from pathlib import Path

import cv2
import numpy as np
from PIL import Image

from ..detector import DetectedRegion, _v5_regions_from_rectangles
from . import crops, layout, page_evidence, precision, verifier
from .local import decode, grayscale, prepare

_HERE = Path(__file__).parent
_load_lock = threading.Lock()
# One page needs about 1.4 GB. Do not let parallel jobs multiply that.
_inference_lock = threading.Lock()


class _Networks:
    def __init__(self, encoder_path: Path):
        import onnxruntime

        def session(path):
            return onnxruntime.InferenceSession(str(path), providers=["CPUExecutionProvider"])

        self._encoder = session(encoder_path)
        self._mask = session(_HERE / "photo_mask.onnx")
        self._boundary = session(_HERE / "boundary.onnx")
        with np.load(_HERE / "weights.npz", allow_pickle=False) as data:
            self.page_weights = data["page"]
            self.crop_weights = data["crop"]
            self._resample_page = data["resample_page"]
            self._resample_crop = data["resample_crop"]

    def features(self, canvas: np.ndarray) -> np.ndarray:
        inputs = {"images": canvas[None], "resample": self._resample_page}
        return self._encoder.run(None, inputs)[0]

    def mask(self, features: np.ndarray) -> np.ndarray:
        logits = self._mask.run(None, {"features": features})[0][0, 0]
        return 1 / (1 + np.exp(-logits))

    def boundary(self, profiles: np.ndarray) -> np.ndarray:
        return self._boundary.run(None, {"profiles": profiles})[0]

    def embed(self, patches: list[np.ndarray]) -> np.ndarray:
        inputs = {"images": np.stack(patches), "resample": self._resample_crop}
        return self._encoder.run(None, inputs)[0].mean((2, 3))


@lru_cache(maxsize=1)
def _load() -> _Networks:
    from ..models import get_v8_encoder_path

    return _Networks(get_v8_encoder_path())


def _networks() -> _Networks:
    with _load_lock:
        return _load()


def _detect_boxes(networks: _Networks, bgr: np.ndarray) -> list[list[float]]:
    """Return [x, y, width, height, angle] boxes in scan pixels."""
    features = networks.features(prepare(bgr))
    prob = networks.mask(features)
    gray = grayscale(bgr)
    size = gray.shape[::-1]
    boxes = layout.recover(prob, gray, decode(prob, gray, size, archive_filter=True))
    if page_evidence.empty_page(gray, prob, boxes):
        return []
    boxes = page_evidence.recover(gray, prob, boxes)
    boxes = precision.adjust(networks.boundary, gray, boxes)
    boxes = [page_evidence.oval(gray, box) for box in boxes]
    boxes = verifier.verify(networks.page_weights, features[0], boxes, size)
    small = cv2.resize(bgr, size, interpolation=cv2.INTER_AREA)
    boxes = crops.adjust(
        networks.embed, networks.crop_weights, networks.page_weights, features[0], small, boxes
    )
    scale = max(bgr.shape[:2]) / max(gray.shape)
    return [[x * scale, y * scale, w * scale, h * scale, angle] for x, y, w, h, angle in boxes]


def detect_photos_v8(
    image: Image.Image,
    min_area_ratio: float = 0.02,
    max_area_ratio: float = 0.80,
) -> list[DetectedRegion]:
    """Detect the inner photographic image of every print on a scan."""
    networks = _networks()
    bgr = cv2.cvtColor(np.asarray(image.convert("RGB")), cv2.COLOR_RGB2BGR)
    with _inference_lock:
        boxes = _detect_boxes(networks, bgr)
    rectangles = [((x, y), (w, h), angle) for x, y, w, h, angle in boxes]
    return _v5_regions_from_rectangles(
        rectangles, image.size, min_area_ratio, max_area_ratio, net_adjust=0
    )
