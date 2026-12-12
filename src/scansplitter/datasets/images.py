"""Cached thumbnails and editor previews, plus the edge-check strip."""

from __future__ import annotations

import io
import math
import threading
from collections import OrderedDict
from pathlib import Path

import cv2
import numpy as np
from PIL import Image

from .catalog import Catalog, CatalogError

THUMB_SIZE = 320
PREVIEW_SIZE = 2048
Image.MAX_IMAGE_PIXELS = 300_000_000


def _render(source: Path, max_side: int, quality: int) -> bytes:
    with Image.open(source) as image:
        image.draft("RGB", (max_side * 2, max_side * 2))  # fast JPEG downscale on decode
        rgb = image.convert("RGB")
    rgb.thumbnail((max_side, max_side), Image.Resampling.LANCZOS)
    buffer = io.BytesIO()
    rgb.save(buffer, format="JPEG", quality=quality)
    return buffer.getvalue()


def cached_image(catalog: Catalog, item: dict, kind: str) -> Path:
    """Path of the cached derivative (``thumbs`` or ``previews``), created on demand."""
    side, quality = (THUMB_SIZE, 80) if kind == "thumbs" else (PREVIEW_SIZE, 88)
    target = catalog.root / kind / f"{item['id']}.jpg"
    if target.is_file():
        return target
    data = _render(catalog.item_path(item), side, quality)
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp = target.with_suffix(f".{threading.get_ident()}.tmp")
    tmp.write_bytes(data)
    tmp.replace(target)
    return target


_decoded: OrderedDict[str, np.ndarray] = OrderedDict()
_decoded_lock = threading.Lock()


def _full_image(catalog: Catalog, item: dict) -> np.ndarray:
    with _decoded_lock:
        if item["id"] in _decoded:
            _decoded.move_to_end(item["id"])
            return _decoded[item["id"]]
    with Image.open(catalog.item_path(item)) as image:
        array = np.asarray(image.convert("RGB"))
    with _decoded_lock:
        _decoded[item["id"]] = array
        while len(_decoded) > 2:  # 90 MP scans are ~270 MB each
            _decoded.popitem(last=False)
    return array


def edge_strip(catalog: Catalog, item: dict, rects: list[list[float]], tile: int = 96) -> bytes:
    """JPEG with one row per box and four zoomed tiles per row (left, right, top, bottom
    edge). Each tile is sampled from the full-resolution scan, axis-aligned to the box, and
    centered on the box edge so a tight box shows the print border split by the tile center."""
    if not rects:
        raise CatalogError("no boxes to check")
    rects = rects[:12]
    array = _full_image(catalog, item)
    rows = []
    for cx, cy, w, h, angle in rects:
        theta = math.radians(angle)
        ux, uy = math.cos(theta), math.sin(theta)  # box x axis
        vx, vy = -math.sin(theta), math.cos(theta)  # box y axis
        tiles = []
        for ex, ey, side in ((-1, 0, h), (1, 0, h), (0, -1, w), (0, 1, w)):
            mx = cx + ex * (w / 2) * ux + ey * (h / 2) * vx
            my = cy + ex * (w / 2) * uy + ey * (h / 2) * vy
            span = max(24.0, min(side, w, h) * 0.12)  # source pixels per tile side
            scale = tile / span
            # Map tile -> image: orient tile x with the box x axis, centered on the edge.
            matrix = np.array([
                [ux / scale, vx / scale, mx - (ux + vx) * span / 2],
                [uy / scale, vy / scale, my - (uy + vy) * span / 2],
            ], dtype=np.float32)
            patch = cv2.warpAffine(
                array, matrix, (tile, tile), flags=cv2.INTER_LINEAR | cv2.WARP_INVERSE_MAP,
                borderMode=cv2.BORDER_CONSTANT, borderValue=(32, 32, 32))
            tiles.append(patch)
        rows.append(np.concatenate(tiles, axis=1))
    strip = np.concatenate(rows, axis=0)
    ok, encoded = cv2.imencode(".jpg", cv2.cvtColor(strip, cv2.COLOR_RGB2BGR),
                               [cv2.IMWRITE_JPEG_QUALITY, 85])
    if not ok:
        raise CatalogError("could not encode edge strip")
    return encoded.tobytes()
