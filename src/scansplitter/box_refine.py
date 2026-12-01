"""Local edge refinement for rough photo boxes (e.g. from a vision LLM).

A vision model is good at finding every print but places edges only roughly.
This module moves each side of a rough rotated rectangle onto the nearby image
evidence, without any network call:

1. ``snap``: each side moves to the strongest straight brightness edge within a
   search band around it (the print/page boundary).
2. ``tighten``: v7's inner-edge tightening moves a side off a uniform light print
   border onto the photographic image.
3. ``sam`` (optional): a MobileSAM box prompt proposes a mask outline instead.

Every refinement is guarded: if it moves the box too far from the rough one
(IoU below ``guard_iou``), the rough box is kept, because the model saw the page
and the local evidence may belong to a neighbouring print or a sleeve edge.
"""

from __future__ import annotations

from dataclasses import dataclass

import cv2
import numpy as np
from PIL import Image

from . import detector as _d
from . import detector_v7 as _v7
from .benchmark_metrics import rotated_iou
from .detector import RotatedRect

_WORK_MAX = 2000


@dataclass(frozen=True)
class RefineConfig:
    snap: bool = True
    tighten: bool = True
    sam: bool = False
    search_ratio: float = 0.04  # snap band, fraction of the side length, each way
    min_contrast: float = 6.0  # mean |gradient| the chosen edge must reach
    peak_ratio: float = 1.6  # chosen edge vs median gradient in the band
    guard_iou: float = 0.80  # keep the rough box if a refinement moves it further
    sam_margin: float = 0.05
    drop_ghosts: bool = False


def quad_to_rect(quad: list[list[float]]) -> RotatedRect:
    return cv2.minAreaRect(np.asarray(quad, dtype=np.float32))


def _axes(angle: float) -> tuple[np.ndarray, np.ndarray]:
    t = np.deg2rad(angle)
    return np.array([np.cos(t), np.sin(t)]), np.array([-np.sin(t), np.cos(t)])


def _snap_rect(gray: np.ndarray, rect: RotatedRect, scale: float, cfg: RefineConfig) -> RotatedRect:
    """Move each side to the strongest straight edge within the search band."""
    (cx, cy), (w, h), ang = rect
    sw, sh = w * scale, h * scale
    if sw < 20 or sh < 20:
        return rect
    pad_x = max(3.0, cfg.search_ratio * sw)
    pad_y = max(3.0, cfg.search_ratio * sh)
    big = ((cx * scale, cy * scale), (sw + 2 * pad_x, sh + 2 * pad_y), ang)
    patch = _v7._deskew_patch(gray, big)
    ph, pw = patch.shape
    gy = np.abs(cv2.Sobel(patch, cv2.CV_32F, 0, 1, ksize=3))
    gx = np.abs(cv2.Sobel(patch, cv2.CV_32F, 1, 0, ksize=3))
    offsets = {}
    # (profile along the normal, band start index, nominal index, direction sign)
    py0, py1 = int(pad_y * 0.2), int(round(2 * pad_y))
    px0, px1 = int(pad_x * 0.2), int(round(2 * pad_x))
    lo_x, hi_x = int(pw * 0.15), int(pw * 0.85)
    lo_y, hi_y = int(ph * 0.15), int(ph * 0.85)
    profiles = {
        "t": gy[:, lo_x:hi_x].mean(axis=1),
        "b": gy[::-1, lo_x:hi_x].mean(axis=1),
        "l": gx[lo_y:hi_y, :].mean(axis=0),
        "r": gx[lo_y:hi_y, ::-1].mean(axis=0),
    }
    for key, prof in profiles.items():
        a, b, nominal = (py0, py1, pad_y) if key in "tb" else (px0, px1, pad_x)
        band = prof[a : b + 1]
        if band.size < 3:
            continue
        i = int(np.argmax(band))
        peak = float(band[i])
        if peak < cfg.min_contrast or peak < cfg.peak_ratio * float(np.median(band)):
            continue
        offsets[key] = (a + i) - nominal  # >0 means the side moves inward
    if not offsets:
        return rect
    o = {k: offsets.get(k, 0.0) for k in "tblr"}
    nw, nh = sw - o["l"] - o["r"], sh - o["t"] - o["b"]
    if nw < 0.5 * sw or nh < 0.5 * sh:
        return rect
    ux, uy = _axes(ang)
    c = np.array([cx * scale, cy * scale]) + ux * (o["l"] - o["r"]) / 2 + uy * (o["t"] - o["b"]) / 2
    return ((float(c[0] / scale), float(c[1] / scale)), (nw / scale, nh / scale), ang)


def _guarded(rough: RotatedRect, new: RotatedRect, cfg: RefineConfig) -> RotatedRect:
    return new if rotated_iou(rough, new) >= cfg.guard_iou else rough


def refine_rects(
    image: Image.Image, rects: list[RotatedRect], cfg: RefineConfig | None = None
) -> list[RotatedRect]:
    """Refine rough rotated rectangles (original pixel coordinates) on ``image``."""
    cfg = cfg or RefineConfig()
    if not rects:
        return []
    width, height = image.size
    scale = min(1.0, _WORK_MAX / max(width, height))
    gray = np.asarray(image.convert("L").resize(
        (max(1, round(width * scale)), max(1, round(height * scale))), Image.BILINEAR
    )).astype(np.float32)
    gray_s = cv2.GaussianBlur(gray, (0, 0), 1.0)
    out = list(rects)
    if cfg.sam:
        rgb = np.asarray(image.convert("RGB"))
        sam = _d._v4_refine_rectangles(rgb, out, prompt_margin_ratio=cfg.sam_margin)
        out = [_guarded(r, s, cfg) for r, s in zip(out, sam, strict=True)]
    if cfg.snap:
        out = [_guarded(r, _snap_rect(gray_s, r, scale, cfg), cfg) for r in out]
    if cfg.tighten:
        out = [_guarded(r, _v7._tighten_rect(gray, r, scale), cfg) for r in out]
    if cfg.drop_ghosts:
        out = _drop_ghosts(image, gray, scale, out)
    return out


def _drop_ghosts(
    image: Image.Image, gray: np.ndarray, scale: float, rects: list[RotatedRect]
) -> list[RotatedRect]:
    """Drop prints seen through a translucent sleeve, relative to the sharp prints
    on the same scan (v7's ghost rule)."""
    width, height = image.size
    g_scale = min(1.0, 1500 / max(width, height))
    g1500 = np.asarray(image.convert("L").resize(
        (max(1, round(width * g_scale)), max(1, round(height * g_scale))), Image.BILINEAR
    )).astype(np.float32)
    gray_e = cv2.GaussianBlur(gray, (0, 0), 0.7)
    items = [
        {"rect": r, "ghost": _v7._ghost_stats(g1500, r, g_scale),
         "sharp": _v7._edge_sharpness(gray_e, r, scale)}
        for r in rects
    ]
    return [a["rect"] for a in _v7._drop_ghosts(items)]
