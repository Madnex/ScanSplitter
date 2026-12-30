"""Adapter for independent evaluation. Never score the full-dev head on dev."""

from functools import lru_cache
from pathlib import Path

import cv2
import numpy as np
import torch

from benchmarks.v8 import train_boundary
from benchmarks.v8.inference import embedder, ensemble, extract, prepare, restore
from scansplitter.detector import _v5_regions_from_rectangles
from scansplitter.detector_v8 import crops, layout, page_evidence, precision, verifier
from scansplitter.detector_v8.local import decode, grayscale


@lru_cache(maxsize=1)
def _load(directory):
    torch.set_num_threads(6)
    return restore(directory / "encoder.pt", directory / "full.pt")


_tilt = lru_cache(maxsize=1)(train_boundary.restore)
_edge = lru_cache(maxsize=1)(train_boundary.restore)


def decode_page(prob, gray, edge, *, archive_filter=True, enhanced=False, tilt=None):
    if tilt is not None and edge is None:
        raise ValueError("Precision requires a boundary model")
    boxes = decode(prob, gray, gray.shape[::-1], archive_filter=archive_filter)
    if edge is None:
        if enhanced:
            raise ValueError("Page evidence requires a boundary model")
        return boxes
    boxes = layout.recover(prob, gray, boxes)
    if enhanced:
        if page_evidence.empty_page(gray, prob, boxes):
            return []
        boxes = page_evidence.recover(gray, prob, boxes)
    boxes = (
        train_boundary.adjust(edge, gray, boxes)
        if tilt is None
        else precision.adjust(ensemble(edge, tilt), gray, boxes)
    )
    return [page_evidence.oval(gray, b) for b in boxes] if enhanced else boxes


@lru_cache(maxsize=2)
def _verifier(path):
    return np.load(path, allow_pickle=False)


@torch.inference_mode()
def predict_boxes(
    net, head, bgr, edge, *, archive_filter, enhanced, weights=None, tilt=None, crop_weights=None
):
    features = extract(net, torch.from_numpy(prepare(bgr)[None]))
    prob = head(features).sigmoid()[0, 0].numpy()
    gray = grayscale(bgr)
    boxes = decode_page(
        prob, gray, edge, archive_filter=archive_filter, enhanced=enhanced, tilt=tilt
    )
    if weights is not None:
        boxes = verifier.verify(weights, features[0].numpy(), boxes, gray.shape[::-1])
    if crop_weights is not None:
        if weights is None:
            raise ValueError("Crop verification requires page weights")
        image = cv2.resize(bgr, gray.shape[::-1], interpolation=cv2.INTER_AREA)
        boxes = crops.adjust(embedder(net), crop_weights, weights, features[0].numpy(), image, boxes)
    return boxes, max(bgr.shape[:2]) / max(gray.shape)


def detect(
    image,
    *,
    directory,
    version=None,
    min_area_ratio=0.0,
    max_area_ratio=1.0,
    archive_filter=False,
    boundary_directory=None,
    enhanced=False,
    verifier_path=None,
    precision_directory=None,
    crop_directory=None,
):
    """Run one scan from a trusted local experiment directory."""
    net, head = _load(Path(directory))
    bgr = cv2.cvtColor(np.asarray(image.convert("RGB")), cv2.COLOR_RGB2BGR)
    edge = _edge(Path(boundary_directory) / "edge5.pt") if boundary_directory else None
    weights = _verifier(Path(verifier_path)) if verifier_path else None
    tilt = _tilt(Path(precision_directory) / "a5.pt") if precision_directory else None
    crop_weights = _verifier(Path(crop_directory) / "crop5.npy") if crop_directory else None
    boxes, scale = predict_boxes(
        net,
        head,
        bgr,
        edge,
        archive_filter=archive_filter,
        enhanced=enhanced,
        weights=weights,
        tilt=tilt,
        crop_weights=crop_weights,
    )
    boxes = [[x * scale, y * scale, w * scale, h * scale, a] for x, y, w, h, a in boxes]
    rects = [((x, y), (w, h), a) for x, y, w, h, a in boxes]
    return _v5_regions_from_rectangles(rects, image.size, min_area_ratio, max_area_ratio, 0)
