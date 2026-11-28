"""Persistent project storage and the review-queue backend.

A *project* is a named, on-disk collection of scans that survives server
restarts. Each project lives in its own directory under the data root:

    <data_dir>/projects/<project_id>/
        project.json          # all project state (atomic-written)
        scans/<scan_id>.jpg    # stored scan images (PDF pages rendered once)
        thumbs/<scan_id>.jpg   # cached 320px-wide thumbnails
        previews/<scan_id>.jpg # cached editor-safe previews

All on-disk names are server-generated ids; client-supplied ids from path
parameters are validated (hex only) before any path is constructed, so there
is no client-controlled path anywhere in this module.
"""

import csv
import hashlib
import io
import json
import os
import re
import shutil
import tempfile
import threading
import uuid
from collections.abc import Callable
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Any

from fastapi import HTTPException
from PIL import Image, PngImagePlugin

from .album_detector import detect_album_pages
from .detector import (
    DetectedRegion,
    crop_rotated_region,
    detect_photos_v3,
    detect_photos_v4,
    detect_photos_v5,
)
from .detector_v7 import detect_photos_v7
from .edge_cleanup import cleanup_photo_edges
from .jobs import JobCancelled, new_artifact, registry, submit_job
from .llm_detector import (
    OpenRouterConfigurationError,
    OpenRouterDetectionError,
    detect_photos_openrouter,
)
from .metadata import (
    create_metadata_exif,
    create_xmp_packet,
    insert_xmp,
    metadata_defaults,
    normalize_metadata_patch,
)
from .pdf_handler import get_pdf_page_count
from .rotator import auto_rotate
from .session import sanitize_name
from .sources import load_source
from .validation import validate_boxes, validate_settings

ProgressCallback = Callable[[int, str], None]
CancelCheck = Callable[[], bool]

# --- Limits (mirrors the single-session upload endpoint) ---
MAX_UPLOAD_BYTES = 200 * 1024 * 1024  # 200 MB
MAX_PDF_PAGES = 200
ALLOWED_UPLOAD_EXTENSIONS = {".jpg", ".jpeg", ".png", ".tif", ".tiff", ".bmp", ".webp", ".pdf"}

# Decompression-bomb guard (kept in sync with api.py).
Image.MAX_IMAGE_PIXELS = 300_000_000

# PDF pages are rendered once, at review resolution, and stored as images.
_PDF_STORE_DPI = 150
_THUMB_WIDTH = 320
# Browsers can fail to decode or draw very large scans into a canvas. Keep
# review images comfortably below common canvas/texture limits; crop and
# export operations still use the untouched full-resolution original.
_EDITOR_PREVIEW_MAX_DIMENSION = 4096

PROJECT_STATUSES = (
    "pending",
    "detecting",
    "auto_approved",
    "needs_review",
    "approved",
    "failed",
)

# Statuses whose boxes are included in an export.
_EXPORTABLE_STATUSES = {"approved", "auto_approved"}
MASTER_FORMATS = {"png", "tiff"}
MANIFEST_FORMATS = {"json", "csv", "both"}
DETECTION_MODES = {
    "scansplitterv3",
    "scansplitterv4",
    "scansplitterv5",
    "scansplitterv7",
    "scansplitterv8",
    "openrouter",
    "album-splitter",
}

DEFAULT_SETTINGS: dict[str, Any] = {
    "detection_mode": "scansplitterv8",
    "album_layout": "auto",
    "min_area_ratio": 2.0,
    "max_area_ratio": 80.0,
    "auto_rotate": True,
    "edge_cleanup_mode": "tight",
    "auto_deskew": False,
    "restore_color": False,
    "upscale_2x": False,
    "format": "jpeg",
    "quality": 85,
    "include_gps": False,
    "master_format": None,
    "organize_folders": False,
    "manifest_format": None,
}

_ID_RE = re.compile(r"[0-9a-f]{32}\Z")


def _now_iso() -> str:
    """UTC timestamp in the schema's ``...Z`` form."""
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _new_id() -> str:
    return uuid.uuid4().hex


def _data_dir() -> Path:
    """Resolve the data root, honoring the ``SCANSPLITTER_DATA_DIR`` override.

    Read lazily (per call) so tests can point the store at a temp directory
    before the first request.
    """
    override = os.environ.get("SCANSPLITTER_DATA_DIR")
    if override:
        return Path(override).expanduser()
    return Path.home() / ".scansplitter"


def _box_to_region(box: dict, image_width: int, image_height: int) -> DetectedRegion:
    """Convert a stored center-based box into a croppable ``DetectedRegion``.

    Mirrors ``api.box_to_detected_region`` but works on the plain-dict box
    shape used in ``project.json`` (``{id, x, y, width, height, angle}`` where
    ``x``/``y`` are the box *center*).
    """
    import math

    import numpy as np

    cx = float(box["x"])
    cy = float(box["y"])
    w = float(box["width"])
    h = float(box["height"])
    angle = float(box.get("angle", 0.0))
    angle_rad = math.radians(angle)

    cos_a, sin_a = math.cos(angle_rad), math.sin(angle_rad)
    corners = []
    for dx, dy in [(-w / 2, -h / 2), (w / 2, -h / 2), (w / 2, h / 2), (-w / 2, h / 2)]:
        x = cx + dx * cos_a - dy * sin_a
        y = cy + dx * sin_a + dy * cos_a
        corners.append((x, y))

    corners = np.array(corners)
    x_min, y_min = corners.min(axis=0)
    x_max, y_max = corners.max(axis=0)

    return DetectedRegion(
        center=(cx, cy),
        size=(w, h),
        angle=angle,
        area=w * h,
        area_ratio=(w * h) / max(1, image_width * image_height),
        x=int(max(0, x_min)),
        y=int(max(0, y_min)),
        width=int(min(image_width, x_max) - max(0, x_min)),
        height=int(min(image_height, y_max) - max(0, y_min)),
    )


def _region_to_box(region: DetectedRegion) -> dict:
    """Convert a detector region into the stored center-based box shape."""
    return {
        "id": _new_id()[:8],
        "x": float(region.center[0]),
        "y": float(region.center[1]),
        "width": float(region.size[0]),
        "height": float(region.size[1]),
        "angle": float(region.angle),
    }


def _run_confidence(boxes: list[dict], width: int, height: int) -> list[dict]:
    """Evaluate confidence flags for a scan via the ``confidence`` module.

    Imported lazily so a spec-compliant module (possibly authored in parallel)
    is resolved at call time, and so tests can inject a placeholder.
    """
    from .confidence import evaluate_scan

    flags = evaluate_scan(boxes, width, height)
    return [{"code": f.code, "box_id": f.box_id, "message": f.message} for f in flags]


class ProjectStore:
    """Filesystem-backed store for projects, guarded by per-project locks."""

    def __init__(self, root: Path) -> None:
        self.root = root
        self.root.mkdir(parents=True, exist_ok=True)
        self._locks_guard = threading.Lock()
        self._locks: dict[str, threading.Lock] = {}
        self._active_detections: dict[tuple[str, str], str] = {}
        # Never replay interrupted work: cloud detection can incur charges.
        for manifest in self.root.glob("*/project.json"):
            try:
                data = json.loads(manifest.read_text())
                changed = False
                for scan in data.get("scans", []):
                    if scan.get("status") == "detecting":
                        scan.update(status="needs_review" if scan.get("boxes") else "pending",
                                    interruption="Detection interrupted. Retry when ready.")
                        changed = True
                if changed:
                    self._write(manifest.parent.name, data)
            except (OSError, ValueError):
                continue

    # --- Path helpers ---

    def _lock_for(self, pid: str) -> threading.Lock:
        with self._locks_guard:
            lock = self._locks.get(pid)
            if lock is None:
                lock = threading.Lock()
                self._locks[pid] = lock
            return lock

    def _project_dir(self, pid: str, must_exist: bool = True) -> Path:
        """Validate ``pid`` (hex only) and return its directory.

        Validation happens before any path construction, so a traversal
        attempt (e.g. ``"../x"``) is rejected as a 404 without touching the
        filesystem.
        """
        if not _ID_RE.fullmatch(pid):
            raise HTTPException(status_code=404, detail="Project not found")
        pdir = self.root / pid
        if must_exist and not (pdir / "project.json").exists():
            raise HTTPException(status_code=404, detail="Project not found")
        return pdir

    def _read(self, pid: str) -> dict:
        pdir = self._project_dir(pid)
        with open(pdir / "project.json", encoding="utf-8") as fh:
            data = json.load(fh)
        stored_settings = dict(data.get("settings", {}))
        if "edge_cleanup_mode" not in stored_settings and "edge_cleanup" in stored_settings:
            stored_settings["edge_cleanup_mode"] = (
                "conservative" if stored_settings["edge_cleanup"] else "off"
            )
        stored_settings.pop("edge_cleanup", None)
        if stored_settings.get("detection_mode") not in DETECTION_MODES:
            stored_settings["detection_mode"] = DEFAULT_SETTINGS["detection_mode"]
        data["settings"] = {**DEFAULT_SETTINGS, **stored_settings}
        data["settings"].pop("remove_dust", None)
        for scan in data.get("scans", []):
            flags = scan.get("flags", [])
            had_count_mismatch = any(flag.get("code") == "count_mismatch" for flag in flags)
            scan["flags"] = [flag for flag in flags if flag.get("code") != "count_mismatch"]
            if (
                had_count_mismatch
                and not scan["flags"]
                and scan.get("status") == "needs_review"
                and scan.get("reviewed_at") is None
            ):
                scan["status"] = "needs_review"
            scan.setdefault("revision", 0)
            scan.setdefault("source_integrity", "legacy_derivative")
            scan.setdefault("metadata", metadata_defaults())
            scan.setdefault("back_of", None)
            scan.pop("ocr_text", None)
            scan.pop("ocr_reviewed", None)
            for box in scan.get("boxes", []):
                restoration = box.get("restoration")
                if isinstance(restoration, dict):
                    restoration.pop("remove_dust", None)
                    if "edge_cleanup_mode" not in restoration and "edge_cleanup" in restoration:
                        restoration["edge_cleanup_mode"] = (
                            "conservative" if restoration["edge_cleanup"] else "off"
                        )
                    restoration.pop("edge_cleanup", None)
        return data

    def _write(self, pid: str, data: dict) -> None:
        """Atomically persist ``data`` (write tmp, then ``os.replace``)."""
        pdir = self._project_dir(pid, must_exist=False)
        tmp = pdir / "project.json.tmp"
        with open(tmp, "w", encoding="utf-8") as fh:
            json.dump(data, fh, indent=2)
        os.replace(tmp, pdir / "project.json")

    @staticmethod
    def _find_scan(data: dict, sid: str) -> dict:
        if not _ID_RE.fullmatch(sid):
            raise HTTPException(status_code=404, detail="Scan not found")
        for scan in data["scans"]:
            if scan["id"] == sid:
                return scan
        raise HTTPException(status_code=404, detail="Scan not found")

    # --- Project CRUD ---

    def create_project(self, name: str) -> dict:
        name = (name or "").strip()
        if not name:
            raise HTTPException(status_code=400, detail="Project name is required")

        pid = _new_id()
        pdir = self.root / pid
        (pdir / "scans").mkdir(parents=True, exist_ok=True)
        (pdir / "thumbs").mkdir(parents=True, exist_ok=True)
        (pdir / "previews").mkdir(parents=True, exist_ok=True)

        now = _now_iso()
        data = {
            "version": 2,
            "id": pid,
            "name": name,
            "created_at": now,
            "updated_at": now,
            "settings": dict(DEFAULT_SETTINGS),
            "scans": [],
        }
        self._write(pid, data)
        return data

    def get_project(self, pid: str) -> dict:
        return self._read(pid)

    def list_projects(self) -> list[dict]:
        summaries = []
        for entry in sorted(self.root.glob("*")):
            if not entry.is_dir() or not _ID_RE.fullmatch(entry.name):
                continue
            manifest = entry / "project.json"
            if not manifest.exists():
                continue
            try:
                with open(manifest, encoding="utf-8") as fh:
                    data = json.load(fh)
            except (OSError, json.JSONDecodeError):
                continue
            summaries.append(
                {
                    "id": data["id"],
                    "name": data["name"],
                    "created_at": data["created_at"],
                    "updated_at": data["updated_at"],
                    "counts": _count_statuses(data["scans"]),
                }
            )
        summaries.sort(key=lambda s: s["updated_at"], reverse=True)
        return summaries

    def update_project(
        self, pid: str, name: str | None = None, settings: dict | None = None
    ) -> dict:
        with self._lock_for(pid):
            data = self._read(pid)
            if name is not None:
                clean = name.strip()
                if not clean:
                    raise HTTPException(status_code=400, detail="Project name is required")
                data["name"] = clean
            if settings:
                unknown = set(settings) - set(DEFAULT_SETTINGS)
                if unknown:
                    raise HTTPException(status_code=400, detail=f"Unknown settings: {sorted(unknown)}")
                merged = dict(data["settings"])
                for key, value in settings.items():
                    if key in DEFAULT_SETTINGS:
                        if key == "master_format" and value is not None and value not in MASTER_FORMATS:
                            raise HTTPException(
                                status_code=400,
                                detail="master_format must be one of: png, tiff",
                            )
                        if key == "manifest_format" and value is not None and value not in MANIFEST_FORMATS:
                            raise HTTPException(
                                status_code=400,
                                detail="manifest_format must be one of: json, csv, both",
                            )
                        if key == "edge_cleanup_mode" and value not in {
                            "off", "conservative", "tight"
                        }:
                            raise HTTPException(
                                status_code=400,
                                detail="edge_cleanup_mode must be one of: off, conservative, tight",
                            )
                        if key == "album_layout" and value not in {
                            "auto", "single", "spread"
                        }:
                            raise HTTPException(
                                status_code=400,
                                detail="album_layout must be one of: auto, single, spread",
                            )
                        if key == "detection_mode" and value not in DETECTION_MODES:
                            raise HTTPException(
                                status_code=400,
                                detail=(
                                    "detection_mode must be one of: scansplitterv8, scansplitterv7, scansplitterv5, "
                                    "scansplitterv4, scansplitterv3, openrouter, "
                                    "album-splitter"
                                ),
                            )
                        merged[key] = value
                data["settings"] = validate_settings(merged)
            data["updated_at"] = _now_iso()
            self._write(pid, data)
            return data

    def update_metadata(
        self, pid: str, scan_ids: list[str] | None, patch: dict[str, Any]
    ) -> list[dict]:
        """Atomically apply a validated partial metadata patch to scans."""
        with self._lock_for(pid):
            data = self._read(pid)
            if scan_ids is not None and not scan_ids:
                raise HTTPException(status_code=400, detail="scan_ids must not be empty")
            targets = data["scans"] if scan_ids is None else [self._find_scan(data, sid) for sid in scan_ids]
            try:
                updated = [
                    normalize_metadata_patch(patch, scan.get("metadata")) for scan in targets
                ]
            except ValueError as exc:
                raise HTTPException(status_code=400, detail=str(exc)) from exc
            for scan, metadata in zip(targets, updated, strict=True):
                scan["metadata"] = metadata
            data["updated_at"] = _now_iso()
            self._write(pid, data)
            return targets

    def pair_scans(self, pid: str, front_sid: str, back_sid: str | None) -> dict:
        """Pair one optional back scan to a front, maintaining a one-to-one relationship."""
        if back_sid == front_sid:
            raise HTTPException(status_code=400, detail="A scan cannot be its own back")
        with self._lock_for(pid):
            data = self._read(pid)
            front = self._find_scan(data, front_sid)
            if back_sid is not None:
                back = self._find_scan(data, back_sid)
                if front.get("back_of") or any(s.get("back_of") == back_sid for s in data["scans"]):
                    raise HTTPException(status_code=400, detail="Pairs must have one front and one back; unlink the existing relationship first")
                for scan in data["scans"]:
                    if scan.get("back_of") == front_sid:
                        scan["back_of"] = None
                back["back_of"] = front_sid
            else:
                for scan in data["scans"]:
                    if scan.get("back_of") == front_sid:
                        scan["back_of"] = None
            data["updated_at"] = _now_iso()
            self._write(pid, data)
            return front

    def delete_project(self, pid: str) -> None:
        with self._lock_for(pid):
            pdir = self._project_dir(pid)
            registry.drop_session(pid)
            shutil.rmtree(pdir)

    # --- Scans ---

    def add_scans(self, pid: str, files) -> list[dict]:
        """Stage the whole batch, preserving immutable originals before commit.

        Accept an iterable so the HTTP layer can enforce aggregate limits
        without retaining every upload in memory.
        """
        pdir = self._project_dir(pid)
        with tempfile.TemporaryDirectory(prefix="import-", dir=pdir) as staging:
            staged = Path(staging)
            entries = []
            total = 0
            for filename, payload in files:
                total += len(payload)
                if len(payload) > MAX_UPLOAD_BYTES or total > 500 * 1024 * 1024:
                    raise HTTPException(status_code=413, detail="Import exceeds 200 MB per file or 500 MB per batch")
                display_name = sanitize_name(filename or "scan")
                ext = Path(display_name).suffix.lower()
                if ext not in ALLOWED_UPLOAD_EXTENSIONS:
                    raise HTTPException(status_code=400, detail=f"Unsupported file type: {ext}")
                source_name = f"{_new_id()}{ext}"
                source = staged / source_name
                source.write_bytes(payload)
                checksum = hashlib.sha256(payload).hexdigest()
                try:
                    pages = get_pdf_page_count(source) if ext == ".pdf" else 1
                    if not 1 <= pages <= MAX_PDF_PAGES:
                        raise ValueError(f"PDF must contain 1–{MAX_PDF_PAGES} pages")
                    for page in range(1, pages + 1):
                        image = load_source(source, page, dpi=_PDF_STORE_DPI)
                        sid = _new_id()
                        # A lossless processing proxy is separate from the retained file.
                        proxy = f"{sid}.png"
                        image.save(staged / proxy, "PNG")
                        entry = _new_scan_entry(sid, display_name, f"scans/{proxy}",
                                                page if ext == ".pdf" else None, image.size)
                        entry.update(source_file=f"originals/{source_name}", source_sha256=checksum,
                                     source_integrity="original", revision=0)
                        entries.append(entry)
                except Exception as exc:
                    if isinstance(exc, HTTPException):
                        raise
                    raise HTTPException(status_code=400, detail=f"Could not read {display_name}: {exc}") from exc
            moved = []
            with self._lock_for(pid):
                manifest = self._read(pid)
                (pdir / "originals").mkdir(exist_ok=True)
                try:
                    for source in staged.iterdir():
                        folder = "scans" if any(e["stored_file"] == f"scans/{source.name}" for e in entries) else "originals"
                        destination = pdir / folder / source.name
                        os.replace(source, destination)
                        moved.append(destination)
                    manifest["scans"].extend(entries)
                    manifest["version"] = 2
                    manifest["updated_at"] = _now_iso()
                    self._write(pid, manifest)
                except Exception:
                    for destination in moved:
                        destination.unlink(missing_ok=True)
                    raise
            return entries

    def _source_image(self, pid: str, scan: dict) -> Image.Image:
        """Load original pixels (300 DPI for PDFs); legacy projects use their retained derivative."""
        path = self._project_dir(pid) / scan.get("source_file", scan["stored_file"])
        return load_source(path, scan.get("page") or 1)

    def _render_crop(self, pid: str, scan: dict, box: dict, settings: dict, image: Image.Image | None = None) -> Image.Image:
        from .rendering import render_crop
        image = image if image is not None else self._source_image(pid, scan)
        scaled = dict(box)
        for key in ("x", "width"):
            scaled[key] *= image.width / scan["width"]
        for key in ("y", "height"):
            scaled[key] *= image.height / scan["height"]
        return render_crop(image, _box_to_region(scaled, image.width, image.height),
                           {**settings, **box.get("restoration", {})})

    def get_scan(self, pid: str, sid: str) -> dict:
        return self._find_scan(self._read(pid), sid)

    def update_scan(
        self,
        pid: str,
        sid: str,
        boxes: list[dict] | None = None,
        status: str | None = None,
        revision: int | None = None,
    ) -> dict:
        if status is not None and status not in ("approved", "needs_review"):
            raise HTTPException(
                status_code=400,
                detail="status may only be set to 'approved' or 'needs_review'",
            )

        with self._lock_for(pid):
            data = self._read(pid)
            scan = self._find_scan(data, sid)
            if revision is not None and revision != scan.get("revision", 0):
                raise HTTPException(status_code=409, detail="This scan changed elsewhere. Your draft is still open; reload the latest scan before saving.")

            if boxes is not None:
                validate_boxes([{**b, "angle": b.get("angle", 0)} for b in boxes], scan["width"], scan["height"])
                clean_boxes = [_normalize_box(b) for b in boxes]
                validate_boxes(clean_boxes, scan["width"], scan["height"])
                geometry_changed = [_box_geometry(box) for box in clean_boxes] != [
                    _box_geometry(box) for box in scan["boxes"]
                ]
                scan["boxes"] = clean_boxes
                scan["detected_count"] = len(clean_boxes)
                scan["flags"] = _run_confidence(clean_boxes, scan["width"], scan["height"])
                # Only crop geometry affects review confidence. Descriptive
                # fields and restoration overrides preserve approval state.
                if status is None and geometry_changed:
                    scan["status"] = "needs_review"

            if status is not None:
                scan["status"] = status
                scan["reviewed_at"] = _now_iso()

            scan["revision"] = scan.get("revision", 0) + 1
            data["updated_at"] = _now_iso()
            self._write(pid, data)
            return scan

    def delete_scan(self, pid: str, sid: str) -> None:
        pdir = self._project_dir(pid)
        with self._lock_for(pid):
            data = self._read(pid)
            scan = self._find_scan(data, sid)
            data["scans"] = [s for s in data["scans"] if s["id"] != sid]
            for remaining in data["scans"]:
                if remaining.get("back_of") == sid:
                    remaining["back_of"] = None
            data["updated_at"] = _now_iso()
            self._write(pid, data)
        # Remove the on-disk artifacts (best effort, outside the manifest lock).
        (pdir / scan["stored_file"]).unlink(missing_ok=True)
        (pdir / "thumbs" / f"{sid}.jpg").unlink(missing_ok=True)
        (pdir / "previews" / f"{sid}.jpg").unlink(missing_ok=True)

    def scan_image_bytes(
        self, pid: str, sid: str, thumb: bool = False, preview: bool = False
    ) -> tuple[bytes, str]:
        """Return an original, thumbnail, or editor-safe scan image.

        ``preview`` is intentionally separate from ``thumb``: it is large
        enough for review work but bounded so an archival-resolution scan
        cannot exhaust the browser's image/canvas limits. It is only a
        display proxy; box coordinates remain relative to the original.
        """
        pdir = self._project_dir(pid)
        data = self._read(pid)
        scan = self._find_scan(data, sid)
        stored = pdir / scan["stored_file"]
        if not stored.exists():
            raise HTTPException(status_code=410, detail="Scan image no longer exists")

        if not thumb and not preview:
            media = "image/png" if stored.suffix.lower() == ".png" else "image/jpeg"
            return stored.read_bytes(), media

        if preview:
            cache_path = pdir / "previews" / f"{sid}.jpg"
            max_size = (_EDITOR_PREVIEW_MAX_DIMENSION, _EDITOR_PREVIEW_MAX_DIMENSION)
            quality = 90
        else:
            cache_path = pdir / "thumbs" / f"{sid}.jpg"
            max_size = (_THUMB_WIDTH, 10_000)
            quality = 85

        # Multiple grid/editor requests can arrive together. Generate a
        # missing cache entry once and atomically publish it so no request can
        # observe a partially written JPEG.
        if not cache_path.exists():
            with self._lock_for(pid):
                if not cache_path.exists():
                    try:
                        # JPEG decoders can downsample during decode. Asking
                        # before conversion avoids allocating the full
                        # 250+ MB RGB buffer of a typical 10k archival scan.
                        with Image.open(stored) as source:
                            source.draft("RGB", max_size)
                            image = source.convert("RGB")
                        image.thumbnail(max_size)
                        output = io.BytesIO()
                        image.save(output, "JPEG", quality=quality)
                    except Exception as exc:
                        raise HTTPException(
                            status_code=422,
                            detail=f"Stored scan image could not be read: {exc}",
                        ) from exc
                    cache_path.parent.mkdir(exist_ok=True)
                    tmp_path = cache_path.with_suffix(".jpg.tmp")
                    tmp_path.write_bytes(output.getvalue())
                    os.replace(tmp_path, cache_path)
        return cache_path.read_bytes(), "image/jpeg"

    def crop_image_bytes(self, pid: str, sid: str, box_id: str, large: bool = False) -> bytes:
        """Render a JPEG preview for one stored photo box.

        Sidebar previews stay lightweight; the bounded large variant retains
        enough detail for inspecting corrected crop edges in the lightbox.
        """
        data = self._read(pid)
        scan = self._find_scan(data, sid)
        box = next((item for item in scan["boxes"] if item["id"] == box_id), None)
        if box is None:
            raise HTTPException(status_code=404, detail="Photo box not found")
        key = hashlib.sha256(json.dumps([box, data["settings"], large], sort_keys=True).encode()).hexdigest()[:24]
        cache = self._project_dir(pid) / "previews" / f"crop-{sid}-{key}.jpg"
        with self._lock_for(pid):
            if not cache.exists():
                image = self._render_crop(pid, scan, box, data["settings"])
                image.thumbnail((2048, 2048) if large else (480, 480))
                cache.parent.mkdir(exist_ok=True)
                image.save(cache, "JPEG", quality=88)
                # Bound stale revisions per scan.
                old = sorted(cache.parent.glob(f"crop-{sid}-*.jpg"), key=lambda p: p.stat().st_mtime)
                for path in old[:-32]:
                    path.unlink(missing_ok=True)
        return cache.read_bytes()

    def export_photo(self, pid: str, sid: str, box_id: str, fmt: str = "jpeg", include_gps: bool = False) -> bytes:
        data = self._read(pid)
        scan = self._find_scan(data, sid)
        box = next((b for b in scan["boxes"] if b["id"] == box_id), None)
        if box is None:
            raise HTTPException(status_code=404, detail="Photo box not found")
        metadata = {**scan.get("metadata", {}), **({"caption": box["caption"]} if box.get("caption") else {})}
        if box.get("date_taken"):
            metadata.update(date=box["date_taken"], date_precision="day", date_label=None)
        return _encode_image(self._render_crop(pid, scan, box, data["settings"]),
                             "png" if fmt == "png" else "jpg", data["settings"]["quality"], metadata, include_gps)

    # --- Detection jobs ---

    def submit_detect_job(self, pid: str, sid: str) -> str:
        """Deduplicate in-flight work and persist only against its starting revision."""
        key = (pid, sid)
        with self._lock_for(pid):
            existing = registry.get(self._active_detections.get(key, ""))
            if existing and existing.status in {"queued", "running"}:
                return existing.job_id
            data = self._read(pid)
            scan = self._find_scan(data, sid)
            revision = scan.get("revision", 0) + 1
            scan.update(status="detecting", revision=revision)
            self._write(pid, data)

            def finished(status):
                if status != "succeeded":
                    self._persist_scan_fields(pid, sid, {"status": "failed" if status == "failed" else ("needs_review" if scan["boxes"] else "pending"),
                        "interruption": "Detection did not finish. Retry when ready."}, revision)

            def worker(progress, cancelled):
                return self._detect_and_persist(pid, sid, progress, cancelled, revision)

            try:
                job = submit_job("detect", pid, worker, on_finished=finished)
            except Exception:
                scan["status"] = "needs_review" if scan["boxes"] else "pending"
                self._write(pid, data)
                raise
            self._active_detections[key] = job.job_id
            return job.job_id

    def _detect_and_persist(self, pid: str, sid: str, progress: ProgressCallback,
                            cancelled: CancelCheck, revision: int | None = None) -> dict:
        data = self._read(pid)
        scan = self._find_scan(data, sid)
        revision = scan.get("revision", 0) if revision is None else revision
        settings = data["settings"]
        try:
            progress(10, "loading scan")
            image = load_source(self._project_dir(pid) / scan["stored_file"])
            progress(25, "sending scan to OpenRouter" if settings["detection_mode"] == "openrouter" else "detecting photo regions")
            try:
                regions = _detect(image, settings)
            except OpenRouterConfigurationError as exc:
                raise HTTPException(status_code=503, detail=str(exc)) from exc
            except OpenRouterDetectionError as exc:
                raise HTTPException(status_code=502, detail=str(exc)) from exc
            boxes = [_region_to_box(r) for r in regions]
            progress(70, "checking crop geometry")
            if cancelled():
                raise JobCancelled
            fields = {"boxes": boxes, "flags": _run_confidence(boxes, image.width, image.height),
                      "detected_count": len(boxes), "status": "needs_review", "interruption": None}
            self._persist_scan_fields(pid, sid, fields, revision)
            return fields
        except Exception:
            self._persist_scan_fields(pid, sid, {"status": "needs_review" if scan["boxes"] else "pending"}, revision)
            raise

    def _persist_scan_fields(self, pid: str, sid: str, fields: dict, revision: int | None = None) -> None:
        with self._lock_for(pid):
            try:
                data = self._read(pid)
                scan = self._find_scan(data, sid)
            except (HTTPException, FileNotFoundError):
                return  # deletion wins over a late worker
            if revision is not None and scan.get("revision", 0) != revision:
                return  # a newer edit or job wins
            scan.update(fields)
            data["updated_at"] = _now_iso()
            self._write(pid, data)

    def submit_detect_pending(self, pid: str, redetect_all: bool = False) -> list[dict]:
        """Queue eligible scans, or every scan when explicitly requested.

        The default preserves reviewed and approved boxes. ``redetect_all`` is
        intentionally opt-in because successful jobs replace existing boxes
        and return every scan to confidence-based review state.
        """
        data = self._read(pid)
        pending = [
            s["id"]
            for s in data["scans"]
            if redetect_all
            or s["status"] in ("pending", "failed")
            or (s["status"] == "needs_review" and not s["boxes"])
        ]
        jobs = []
        for sid in pending:
            try:
                jobs.append({"scan_id": sid, "job_id": self.submit_detect_job(pid, sid)})
            except HTTPException as exc:
                if exc.status_code == 429 and jobs:
                    break
                raise
        return jobs

    # --- Export ---

    def submit_export_job(
        self,
        pid: str,
        fmt: str | None = None,
        quality: int | None = None,
        include_gps: bool | None = None,
        master_format: str | None = None,
        organize_folders: bool | None = None,
        manifest_format: str | None = None,
        scan_ids: set[str] | None = None,
        include_unapproved: bool = False,
        archive_bundle: bool = False,
        include_originals: bool = False,
    ) -> str:
        data = self._read(pid)  # validates the project exists up front
        settings = data["settings"]
        out_format = (fmt or settings["format"]).lower()
        out_quality = quality if quality is not None else settings["quality"]
        out_include_gps = bool(include_gps) if include_gps is not None else False
        out_master = master_format if master_format is not None else settings["master_format"]
        out_organize = organize_folders if organize_folders is not None else bool(settings["organize_folders"])
        out_manifest = manifest_format if manifest_format is not None else settings["manifest_format"]
        _validate_artifact_formats(out_master, out_manifest)

        if include_originals and not archive_bundle:
            raise HTTPException(400, "Original inclusion requires an archive bundle")

        def worker(progress: ProgressCallback, cancelled: CancelCheck) -> dict:
            if archive_bundle:
                from .archive_bundle import build_archive_bundle
                payload = build_archive_bundle(self, pid, out_format, out_quality, out_include_gps,
                    out_master, include_originals, progress, cancelled, new_artifact())
                return {"__download_path": payload}
            payload = self._build_export_zip(
                pid, out_format, out_quality, out_include_gps, progress, cancelled,
                out_master, out_organize, out_manifest, scan_ids, include_unapproved, artifact_path=new_artifact(),
            )
            return {"__download_path": payload}

        return submit_job("export", pid, worker).job_id

    def submit_scan_export_job(
        self,
        pid: str,
        sid: str,
        fmt: str | None = None,
        quality: int | None = None,
        include_gps: bool | None = None,
        master_format: str | None = None,
        organize_folders: bool | None = None,
        manifest_format: str | None = None,
    ) -> str:
        """Export one review page regardless of its current approval state."""
        scan = self._find_scan(self._read(pid), sid)
        if not scan["boxes"]:
            raise HTTPException(status_code=400, detail="Scan has no photo boxes to crop")
        return self.submit_export_job(
            pid,
            fmt=fmt,
            quality=quality,
            include_gps=include_gps,
            master_format=master_format,
            organize_folders=organize_folders,
            manifest_format=manifest_format,
            scan_ids={sid},
            include_unapproved=True,
        )

    def submit_delivery_job(self, pid: str, target: str, config: dict[str, Any]) -> str:
        """Build canonical artifacts and send them to one explicit target."""
        data = self._read(pid)
        settings = data["settings"]
        from .delivery import DELIVERY_REQUIRED_FIELDS

        if target not in DELIVERY_REQUIRED_FIELDS:
            raise HTTPException(status_code=400, detail="Unknown delivery target")
        master_format = config.get("master_format", settings["master_format"])
        manifest_format = config.get("manifest_format", settings["manifest_format"])
        organize_folders = config.get("organize_folders", settings["organize_folders"])
        if target == "immich":
            master_format = None
            manifest_format = None
            organize_folders = False
        _validate_artifact_formats(master_format, manifest_format)

        def worker(progress: ProgressCallback, cancelled: CancelCheck) -> dict:
            from .delivery import (
                DeliveryJournal,
                upload_immich,
                upload_nextcloud,
                write_watched_folder,
            )

            snapshot = self._read(pid) if target == "folder" else None
            sources: dict[str, str] = {}
            if snapshot is not None:
                pdir = self._project_dir(pid)
                for scan in snapshot["scans"]:
                    if not scan["boxes"]:
                        continue
                    source = scan.get("source_file")
                    if not source or not (pdir / source).is_file():
                        raise HTTPException(status_code=409, detail=f"Original missing for {scan['original_name']}")
                    sources.setdefault(source, sanitize_name(scan["original_name"]))
                if not sources:
                    raise HTTPException(status_code=400, detail="Project has no crops to export")

            progress(5, "building export artifacts")
            payload = self._build_export_zip(
                pid, settings["format"].lower(), settings["quality"], bool(config.get("include_gps")),
                progress, cancelled, master_format, bool(organize_folders), manifest_format,
                artifact_path=new_artifact(), include_unapproved=target == "folder",
                by_photo_date=target == "folder", project_data=snapshot,
            )
            progress(92, f"delivering to {target}")
            identity = {key: value for key, value in config.items() if key not in {"password", "api_key"}}
            journal_id = hashlib.sha256(json.dumps([target, identity], sort_keys=True).encode()).hexdigest()
            journal = DeliveryJournal(self._project_dir(pid) / "deliveries" / f"{journal_id}.json", cancelled)

            dispatch = {
                "folder": lambda: write_watched_folder(
                    payload, Path(config["destination"]), bool(config.get("overwrite", False)), journal=journal
                ),
                "nextcloud": lambda: upload_nextcloud(
                    payload,
                    config["base_url"],
                    config["username"],
                    config["password"],
                    config.get("folder", "ScanSplitter"), journal=journal, overwrite=bool(config.get("overwrite", False)),
                ),
                "immich": lambda: upload_immich(
                    payload, config["server_url"], config["api_key"], journal=journal
                ),
            }
            try:
                with self._lock_for(f"delivery-{pid}-{journal_id}"):
                    journal = DeliveryJournal(self._project_dir(pid) / "deliveries" / f"{journal_id}.json", cancelled)
                    count = dispatch[target]()
                    if target == "folder":
                        self._archive_delivery_sources(pid, sources, config["archive_destination"], cancelled)
                    return {"target": target, "count": count, "resumed": journal.skipped}
            finally:
                if isinstance(payload, Path):
                    payload.unlink(missing_ok=True)

        return submit_job("project-delivery", pid, worker).job_id

    def _archive_delivery_sources(
        self, pid: str, sources: dict[str, str], destination: str, cancelled: CancelCheck,
    ) -> None:
        import subprocess
        from collections import Counter

        names = Counter(name.casefold() for name in sources.values())
        for source, filename in sources.items():
            if cancelled():
                raise JobCancelled
            if names[filename.casefold()] > 1:
                name = Path(filename)
                filename = f"{name.stem}-{Path(source).stem}{name.suffix}"
            try:
                subprocess.run(
                    ["rclone", "copyto", "--checksum", "--", str(self._project_dir(pid) / source),
                     f"{destination.rstrip('/')}/{filename}"],
                    check=True, capture_output=True, timeout=300,
                )
            except (OSError, subprocess.SubprocessError) as exc:
                raise HTTPException(status_code=502, detail=f"Could not archive original: {filename}") from exc

    def submit_restoration_preview_job(self, pid: str, sid: str, box_id: str | None) -> str:
        """Build an ephemeral before/after JPEG for one crop."""
        data = self._read(pid)
        scan = self._find_scan(data, sid)
        boxes = scan["boxes"]
        if not boxes:
            raise HTTPException(status_code=400, detail="Scan has no photo boxes to preview")
        box = next((item for item in boxes if item["id"] == box_id), None) if box_id else boxes[0]
        if box is None:
            raise HTTPException(status_code=404, detail="Photo box not found")

        def worker(progress: ProgressCallback, cancelled: CancelCheck) -> dict:
            import cv2
            import numpy as np

            from .jobs import JobCancelled
            from .restoration import apply_restorations, comparison_image

            progress(15, "cropping photo")
            if cancelled():
                raise JobCancelled
            stored = self._project_dir(pid) / scan["stored_file"]
            source = Image.open(stored).convert("RGB")
            cv_image = cv2.cvtColor(np.array(source), cv2.COLOR_RGB2BGR)
            region = _box_to_region(box, source.width, source.height)
            cropped = crop_rotated_region(cv_image, region)
            if cropped.size == 0:
                raise HTTPException(status_code=400, detail="Photo box produced an empty crop")
            before = Image.fromarray(cv2.cvtColor(cropped, cv2.COLOR_BGR2RGB))
            effective_settings = {**data["settings"], **box.get("restoration", {})}
            before, _ = cleanup_photo_edges(
                before, _effective_edge_cleanup_mode(data["settings"], effective_settings)
            )
            if data["settings"]["auto_rotate"]:
                before, _ = auto_rotate(before)
            progress(55, "applying restoration")
            after, detail = apply_restorations(before, effective_settings)
            before = _apply_manual_rotation(before, effective_settings)
            after = _apply_manual_rotation(after, effective_settings)
            preview = comparison_image(before, after, detail)
            output = io.BytesIO()
            preview.save(output, "JPEG", quality=88)
            return {"detail": detail, "__download_bytes": output.getvalue()}

        return submit_job("restoration-preview", pid, worker).job_id

    def _build_export_zip(
        self,
        pid: str,
        out_format: str,
        out_quality: int,
        include_gps: bool,
        progress: ProgressCallback,
        cancelled: CancelCheck,
        master_format: str | None = None,
        organize_folders: bool = False,
        manifest_format: str | None = None,
        scan_ids: set[str] | None = None,
        include_unapproved: bool = False,
        artifact_path: Path | None = None,
        by_photo_date: bool = False,
        project_data: dict[str, Any] | None = None,
    ) -> bytes | Path:
        import zipfile

        from .jobs import JobCancelled

        data = project_data if project_data is not None else self._read(pid)
        pdir = self._project_dir(pid)
        ext = "png" if out_format == "png" else "jpg"

        exportable = [
            scan
            for scan in data["scans"]
            if (include_unapproved or scan["status"] in _EXPORTABLE_STATUSES)
            and (scan_ids is None or scan["id"] in scan_ids)
        ]

        buffer = artifact_path or io.BytesIO()
        used_names: set[str] = set()
        records: list[dict[str, Any]] = []
        wants_manifest = manifest_format in MANIFEST_FORMATS
        with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as zf:
            total = max(1, len(exportable))
            for index, scan in enumerate(exportable):
                if cancelled():
                    raise JobCancelled
                progress(int(90 * index / total), f"exporting scan {index + 1}/{total}")

                stored = pdir / scan["stored_file"]
                if not stored.exists() or not scan["boxes"]:
                    continue
                source_image = self._source_image(pid, scan)
                stem = _sanitize_stem(scan["original_name"])
                metadata = scan.get("metadata") or metadata_defaults()

                for photo_index, box in enumerate(scan["boxes"], 1):
                    if cancelled():
                        raise JobCancelled
                    crop_pil = self._render_crop(pid, scan, box, data["settings"], source_image)

                    crop_metadata = dict(metadata)
                    capture = box.get("date_taken")
                    if capture:
                        crop_metadata.update(date=capture, date_precision="day", date_label=None)
                    if by_photo_date:
                        folder = f"{capture[:4]}/{capture[5:7]}" if capture else "unbekannt"
                    else:
                        folder = _metadata_folder(crop_metadata) if organize_folders else ""
                    if box.get("caption"):
                        crop_metadata["caption"] = box["caption"]
                    payload = _encode_image(
                        crop_pil, ext, out_quality, crop_metadata, include_gps
                    )

                    default_stem = f"{stem}_{photo_index}"
                    photo_stem = _sanitize_stem(box["filename"]) if box.get("filename") else default_stem
                    base = f"{folder}/{photo_stem}" if folder else photo_stem
                    name = _unique_name(base, ext, used_names)
                    zf.writestr(name, payload)
                    master_name = None
                    if master_format in MASTER_FORMATS:
                        master_ext = "png" if master_format == "png" else "tif"
                        master_base = f"masters/{folder}/{photo_stem}" if folder else f"masters/{photo_stem}"
                        master_name = _unique_name(master_base, master_ext, used_names)
                        zf.writestr(
                            master_name,
                            _encode_image(crop_pil, master_ext, out_quality, crop_metadata, include_gps),
                        )
                    if wants_manifest:
                        manifest_metadata = dict(crop_metadata)
                        if not include_gps:
                            manifest_metadata.pop("latitude", None)
                            manifest_metadata.pop("longitude", None)
                        records.append({
                            "project_id": pid,
                            "scan_id": scan["id"],
                            "box_id": box["id"],
                            "source": scan["original_name"],
                            "output": name,
                            "master": master_name,
                            "sha256": hashlib.sha256(payload).hexdigest(),
                            "metadata": manifest_metadata,
                            "restoration": {**data["settings"], **box.get("restoration", {})},
                        })

            manifest_stem = "digitization-manifest"
            if by_photo_date and wants_manifest:
                stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
                manifest_stem = f"{manifest_stem}-{stamp}-{uuid.uuid4().hex[:12]}"
            if manifest_format in {"json", "both"}:
                zf.writestr(f"{manifest_stem}.json", json.dumps(records, indent=2))
            if manifest_format in {"csv", "both"}:
                csv_buffer = io.StringIO()
                writer = csv.DictWriter(csv_buffer, fieldnames=["project_id", "scan_id", "box_id", "source", "output", "master", "sha256"])
                writer.writeheader()
                writer.writerows({key: record[key] for key in writer.fieldnames} for record in records)
                zf.writestr(f"{manifest_stem}.csv", csv_buffer.getvalue())

        return artifact_path if artifact_path else buffer.getvalue()


# --- Module-level helpers ---


def _new_scan_entry(
    sid: str, original_name: str, stored_file: str, page: int | None, size: tuple[int, int]
) -> dict:
    return {
        "id": sid,
        "original_name": original_name,
        "stored_file": stored_file,
        "page": page,
        "width": size[0],
        "height": size[1],
        "status": "pending",
        "boxes": [],
        "flags": [],
        "detected_count": None,
        "reviewed_at": None,
        "metadata": metadata_defaults(),
        "back_of": None,
    }


def _normalize_box(box: dict) -> dict:
    """Coerce a client box into the stored center-based shape."""
    normalized = {
        "id": str(box.get("id") or _new_id()[:8]),
        "x": float(box["x"]),
        "y": float(box["y"]),
        "width": float(box["width"]),
        "height": float(box["height"]),
        "angle": float(box.get("angle", 0.0)),
    }
    overrides = box.get("restoration")
    if isinstance(overrides, dict):
        for key in {"auto_deskew", "restore_color", "upscale_2x", "edge_cleanup"} & overrides.keys():
            if not isinstance(overrides[key], bool):
                raise HTTPException(status_code=400, detail=f"{key} must be a boolean")
        normalized_overrides = {
            key: bool(value)
            for key, value in overrides.items()
            if key in {"auto_deskew", "restore_color", "upscale_2x"}
        }
        cleanup_mode = overrides.get("edge_cleanup_mode")
        if cleanup_mode is None and "edge_cleanup" in overrides:
            cleanup_mode = "conservative" if overrides["edge_cleanup"] else "off"
        if cleanup_mode is not None:
            if cleanup_mode not in {"off", "conservative", "tight"}:
                raise HTTPException(
                    status_code=400,
                    detail="edge_cleanup_mode must be one of: off, conservative, tight",
                )
            normalized_overrides["edge_cleanup_mode"] = cleanup_mode
        manual_rotation = overrides.get("manual_rotation")
        if manual_rotation is not None:
            if (
                isinstance(manual_rotation, bool)
                or not isinstance(manual_rotation, (int, float))
                or manual_rotation not in {0, 90, 180, 270}
            ):
                raise HTTPException(
                    status_code=400,
                    detail="manual_rotation must be one of: 0, 90, 180, 270",
                )
            normalized_overrides["manual_rotation"] = int(manual_rotation)
        normalized["restoration"] = normalized_overrides
    if box.get("date_taken") not in (None, ""):
        try:
            capture = date.fromisoformat(box["date_taken"])
            if capture.isoformat() != box["date_taken"]:
                raise ValueError
        except (TypeError, ValueError) as exc:
            raise HTTPException(status_code=400, detail="Photo date must be YYYY-MM-DD") from exc
        normalized["date_taken"] = capture.isoformat()
    for field, limit in (("filename", 255), ("caption", 2000)):
        value = box.get(field)
        if value is not None and not isinstance(value, str):
            raise HTTPException(status_code=400, detail=f"Box {field} must be text")
        value = value.strip() if isinstance(value, str) else ""
        if len(value) > limit:
            raise HTTPException(status_code=400, detail=f"Box {field} is too long")
        if value:
            normalized[field] = value
    return normalized


def _box_geometry(box: dict) -> tuple:
    """Stable geometry identity used to decide whether review is invalidated."""
    return (
        str(box["id"]),
        float(box["x"]),
        float(box["y"]),
        float(box["width"]),
        float(box["height"]),
        float(box.get("angle", 0.0)),
    )


def _detect(image: Image.Image, settings: dict) -> list[DetectedRegion]:
    from .detection import detect_regions
    return detect_regions(image, settings["detection_mode"], settings.get("min_area_ratio", 2) / 100,
        settings.get("max_area_ratio", 80) / 100, settings.get("album_layout", "auto"), {
            "scansplitterv3": detect_photos_v3, "scansplitterv4": detect_photos_v4,
            "scansplitterv5": detect_photos_v5, "scansplitterv7": detect_photos_v7, "album-splitter": detect_album_pages,
            "openrouter": detect_photos_openrouter,
        })


def _effective_edge_cleanup_mode(settings: dict, effective_settings: dict) -> str:
    """Album pages keep their physical margins and handwritten edge notes."""
    if settings.get("detection_mode") == "album-splitter":
        return "off"
    return str(effective_settings.get("edge_cleanup_mode", "tight"))


def _apply_manual_rotation(image: Image.Image, effective_settings: dict) -> Image.Image:
    """Apply the stored final clockwise rotation without resampling pixels."""
    rotation = effective_settings.get("manual_rotation", 0)
    operation = {
        90: Image.Transpose.ROTATE_270,
        180: Image.Transpose.ROTATE_180,
        270: Image.Transpose.ROTATE_90,
    }.get(rotation)
    return image.transpose(operation) if operation is not None else image


def _count_statuses(scans: list[dict]) -> dict:
    counts = {status: 0 for status in PROJECT_STATUSES}
    counts["total"] = len(scans)
    for scan in scans:
        status = scan.get("status")
        if status in counts:
            counts[status] += 1
    return counts


def _sanitize_stem(name: str) -> str:
    """A filesystem-safe stem from an original filename (no extension)."""
    stem = Path(name).stem or "photo"
    return sanitize_name(stem, default="photo", allow_dot=False).strip("_") or "photo"


def _metadata_folder(metadata: dict) -> str:
    parts = []
    for value in (metadata.get("album"), (metadata.get("date") or "")[:4], metadata.get("event")):
        if value:
            parts.append(sanitize_name(str(value), default="Unsorted"))
    return "/".join(parts) or "Unsorted"


def _validate_artifact_formats(master_format: str | None, manifest_format: str | None) -> None:
    if master_format is not None and master_format not in MASTER_FORMATS:
        raise HTTPException(status_code=400, detail="master_format must be one of: png, tiff")
    if manifest_format is not None and manifest_format not in MANIFEST_FORMATS:
        raise HTTPException(status_code=400, detail="manifest_format must be one of: json, csv, both")


def _encode_image(
    image: Image.Image,
    ext: str,
    quality: int,
    metadata: dict[str, Any],
    include_gps: bool,
    original_exif: bytes | None = None,
) -> bytes:
    output = io.BytesIO()
    exif = original_exif or create_metadata_exif(metadata, include_gps)
    xmp = create_xmp_packet(metadata)
    if ext == "jpg":
        image.save(output, "JPEG", quality=quality)
        payload = output.getvalue()
        if exif:
            from .exif_handler import apply_exif_to_jpeg

            payload = apply_exif_to_jpeg(payload, exif)
        return insert_xmp(payload, xmp) if xmp else payload
    if ext == "png":
        pnginfo = PngImagePlugin.PngInfo()
        if xmp:
            pnginfo.add_itxt("XML:com.adobe.xmp", xmp.decode("utf-8"))
        image.save(output, "PNG", optimize=True, exif=exif or b"", pnginfo=pnginfo)
        return output.getvalue()
    tiff_exif = Image.Exif()
    if exif:
        tiff_exif.load(exif)
    if xmp:
        tiff_exif[700] = xmp
    image.save(
        output,
        "TIFF",
        exif=tiff_exif,
    )
    return output.getvalue()


def _unique_name(base: str, ext: str, used: set[str]) -> str:
    """Return ``base.ext`` (or a ``base_N.ext`` variant) unused in ``used``."""
    candidate = f"{base}.{ext}"
    counter = 2
    while candidate.casefold() in used:
        candidate = f"{base}_{counter}.{ext}"
        counter += 1
    used.add(candidate.casefold())
    return candidate


# --- Store singleton (keyed by resolved root so tests stay isolated) ---

_store_guard = threading.Lock()
_stores: dict[str, ProjectStore] = {}


def get_project_store() -> ProjectStore:
    """Return the store for the current data root (created on first use)."""
    root = (_data_dir() / "projects").resolve()
    key = str(root)
    with _store_guard:
        store = _stores.get(key)
        if store is None:
            store = ProjectStore(root)
            _stores[key] = store
        return store
