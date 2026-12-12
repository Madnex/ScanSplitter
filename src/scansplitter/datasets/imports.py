"""Importers: public pool, private benchmark, projects and local folders.

All importers are idempotent (items are keyed by the sha256 of the image bytes), never
modify their sources, and report counts. Pool files are only read in place; everything
else is hardlinked (or copied) into ``items/<sha>.<ext>``.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import tempfile
from collections.abc import Callable
from pathlib import Path
from typing import Any

from PIL import Image

from ..session import sanitize_name
from .catalog import Catalog, CatalogError

IMAGE_EXTENSIONS = {".jpg", ".jpeg", ".png", ".tif", ".tiff", ".bmp", ".webp"}
_HEX_ID = re.compile(r"^[0-9a-f]{6,64}$")
Progress = Callable[[int, str], None]
Cancelled = Callable[[], bool]


def _noop(percent: int, stage: str) -> None:
    del percent, stage


def _never() -> bool:
    return False


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def image_size(path: Path) -> tuple[int, int] | None:
    Image.MAX_IMAGE_PIXELS = 300_000_000
    try:
        with Image.open(path) as image:
            return image.size
    except Exception:
        return None


def store_file(catalog: Catalog, source: Path, sha: str) -> str:
    """Hardlink (or copy) ``source`` to ``items/<sha>.<ext>``; returns the relative path."""
    ext = source.suffix.lower()
    if ext not in IMAGE_EXTENSIONS:
        raise CatalogError(f"unsupported image type {ext!r}")
    rel = Path("items") / f"{sha}{ext}"
    dest = catalog.root / rel
    if not dest.exists():
        dest.parent.mkdir(parents=True, exist_ok=True)
        try:
            os.link(source, dest)
        except OSError:
            fd, tmp = tempfile.mkstemp(dir=dest.parent, suffix=".tmp")
            os.close(fd)
            try:
                shutil.copyfile(source, tmp)
                os.replace(tmp, dest)
            finally:
                Path(tmp).unlink(missing_ok=True)
    return str(rel)


def _result(**extra: Any) -> dict[str, Any]:
    return {"added": 0, "existing": 0, "missing": 0, "bad_lines": 0, "skipped": 0, **extra}


def _slug(value: Any, default: str) -> str:
    return sanitize_name(str(value) if value else None, default)[:60]


# --- public pool ------------------------------------------------------------


def import_pool(catalog: Catalog, progress: Progress = _noop, cancelled: Cancelled = _never,
                only_source: str | None = None) -> dict[str, Any]:
    """Read ``pool/<source>/records.jsonl``. The pool is read-only and may be mid-write:
    unparsable lines (a partial tail) and files not yet on disk are skipped and counted,
    and a re-run picks them up."""
    pool = catalog.root / "pool"
    result = _result(sources={})
    if not pool.is_dir():
        return result
    source_dirs = sorted(p for p in pool.iterdir() if p.is_dir()
                         and (only_source is None or p.name == only_source))
    for index, source_dir in enumerate(source_dirs):
        records = source_dir / "records.jsonl"
        if not records.is_file():
            continue
        counts = {"added": 0, "existing": 0, "missing": 0, "bad_lines": 0}
        text = records.read_text(errors="replace")
        for line in text.splitlines():
            if cancelled():
                break
            line = line.strip()
            if not line:
                continue
            try:
                rec = json.loads(line)
                sha = str(rec["sha256"]).lower()
                name = str(rec["file"])
            except (ValueError, KeyError, TypeError):
                counts["bad_lines"] += 1
                continue
            if not re.fullmatch(r"[0-9a-f]{64}", sha):
                counts["bad_lines"] += 1
                continue
            rel = Path("pool") / source_dir.name / name
            if rel.is_absolute() or ".." in Path(name).parts:
                counts["bad_lines"] += 1
                continue
            path = catalog.item_path({"file": str(rel)})
            if not path.is_file():
                counts["missing"] += 1
                continue
            width, height = rec.get("width"), rec.get("height")
            if not (isinstance(width, int) and isinstance(height, int)):
                size = image_size(path)
                if size is None:
                    counts["bad_lines"] += 1
                    continue
                width, height = size
            source = str(rec.get("source") or source_dir.name)
            collection = rec.get("collection")
            group = f"pool:{_slug(source, source_dir.name)}"
            if collection:
                group += f":{_slug(collection, 'misc')}"
            added = catalog.add_item({
                "id": sha, "file": str(rel), "width": width, "height": height,
                "source": f"pool:{source_dir.name}", "privacy": "public",
                "license": rec.get("license"), "license_url": rec.get("license_url"),
                "attribution": rec.get("attribution"), "page_url": rec.get("page_url"),
                "image_url": rec.get("image_url"), "title": rec.get("title"),
                "group": group,
                "meta": {k: rec[k] for k in ("item_id", "collection", "date_hint",
                                             "retrieved_at", "screen") if k in rec},
            })
            counts["added" if added else "existing"] += 1
        result["sources"][source_dir.name] = counts
        for key, value in counts.items():
            result[key] += value
        progress(int(100 * (index + 1) / len(source_dirs)), f"pool/{source_dir.name}")
    return result


# --- private benchmark --------------------------------------------------------


def import_benchmark(catalog: Catalog, manifest_file: Path | None = None,
                     progress: Progress = _noop, cancelled: Cancelled = _never) -> dict[str, Any]:
    """Import the private benchmark as gold/private. Prefers ``manifest-v2.json`` (group,
    tier, negatives) and falls back to ``manifest-inner.json`` (group = project, tier dev)."""
    from .export import _harness  # lazy: dev-only benchmarks package

    hc_paths = _harness()[1]

    if manifest_file is None:
        manifest_file = hc_paths.manifest_path()
        if not manifest_file.is_file():
            manifest_file = hc_paths.inner_manifest_path()
    if not manifest_file.is_file():
        raise CatalogError(f"no benchmark manifest at {manifest_file}")
    data = json.loads(manifest_file.read_text())
    cases = data["cases"]
    result = _result(duplicates=0, manifest=str(manifest_file))
    for index, case in enumerate(cases):
        if cancelled():
            break
        path = Path(case["image"])
        if not path.is_file():
            result["missing"] += 1
            continue
        sha = sha256_file(path)
        if catalog.has_item(sha):
            result["existing"] += 1
            continue
        group = case.get("group") or case.get("project") or "benchmark"
        size = case.get("image_size") or image_size(path) or (None, None)
        added = catalog.add_item({
            "id": sha, "file": store_file(catalog, path, sha),
            "width": size[0], "height": size[1],
            "source": "benchmark", "privacy": "private", "group": str(group),
            "tier": case.get("tier", "dev") if case.get("group") else "dev",
            "label_status": "gold",
            "gt_rects": case["rectangles"], "negatives": case.get("negatives", []),
            "tags": [t for t in case.get("tags", []) if t not in ("real", "inner_photo")],
            "case_id": case["id"],
            "annotation_status": case.get("annotation_status", "inner_photo_verified"),
            "reviewed_at": None, "title": case["id"],
            "meta": {"source_suite": case.get("source_suite") or case.get("suite"),
                     "scenario": case.get("scenario")},
        })
        result["added" if added else "duplicates"] += 1
        progress(int(100 * (index + 1) / len(cases)), f"benchmark {index + 1}/{len(cases)}")
    return result


# --- projects -----------------------------------------------------------------


def import_projects(catalog: Catalog, project_id: str | None = None,
                    progress: Progress = _noop, cancelled: Cancelled = _never) -> dict[str, Any]:
    """Approved project scans become ``prelabeled`` (project boxes may include the border).
    Group = first six hex digits of the project id, matching ``export-project --group``."""
    from ..projects import _data_dir

    root = _data_dir() / "projects"
    if project_id is not None and not _HEX_ID.match(project_id):
        raise CatalogError("project id must be hex")
    dirs = sorted(p for p in root.glob("*") if (p / "project.json").is_file()
                  and (project_id is None or p.name.startswith(project_id)))
    result = _result(projects=len(dirs))
    for p_index, project_dir in enumerate(dirs):
        data = json.loads((project_dir / "project.json").read_text())
        group = project_dir.name[:6]
        for scan in data.get("scans", []):
            if cancelled():
                return result
            if scan.get("status") not in ("approved", "auto_approved") or not scan.get("boxes"):
                result["skipped"] += 1
                continue
            path = Path(os.path.normpath(project_dir / scan["stored_file"]))
            if not path.is_relative_to(project_dir) or not path.is_file():
                result["missing"] += 1
                continue
            sha = sha256_file(path)
            if catalog.has_item(sha):
                result["existing"] += 1
                continue
            rects = [[b["x"], b["y"], b["width"], b["height"], b.get("angle", 0.0)]
                     for b in scan["boxes"]]
            catalog.add_item({
                "id": sha, "file": store_file(catalog, path, sha),
                "width": scan.get("width"), "height": scan.get("height"),
                "source": f"project:{project_dir.name}", "privacy": "private", "group": group,
                "label_status": "prelabeled", "gt_rects": rects,
                "prelabels": {"project": {"rects": rects, "model": "approved-project-boxes",
                                          "runtime": None, "ts": scan.get("reviewed_at")}},
                "annotation_status": "project_boxes_unverified",
                "title": scan.get("original_name"),
                "meta": {"project_name": data.get("name"), "scan_id": scan.get("id")},
            })
            result["added"] += 1
        progress(int(100 * (p_index + 1) / len(dirs)), f"project {project_dir.name[:6]}")
    return result


# --- local folder -------------------------------------------------------------


def import_folder(catalog: Catalog, folder: Path, group: str | None = None,
                  progress: Progress = _noop, cancelled: Cancelled = _never) -> dict[str, Any]:
    """Import every image under ``folder`` as private/unlabeled. Local mode only (the
    caller enforces it); the originals are never modified."""
    folder = folder.expanduser()
    if not folder.is_dir():
        raise CatalogError(f"{folder} is not a directory")
    files = sorted(p for p in folder.rglob("*")
                   if p.is_file() and p.suffix.lower() in IMAGE_EXTENSIONS
                   and not any(part.startswith(".") for part in p.relative_to(folder).parts))
    name = _slug(folder.name, "folder")
    result = _result(files=len(files))
    for index, path in enumerate(files):
        if cancelled():
            break
        sha = sha256_file(path)
        if catalog.has_item(sha):
            result["existing"] += 1
            continue
        size = image_size(path)
        if size is None:
            result["bad_lines"] += 1
            continue
        catalog.add_item({
            "id": sha, "file": store_file(catalog, path, sha), "width": size[0],
            "height": size[1], "source": f"folder:{name}", "privacy": "private",
            "group": group if group is not None else name, "title": path.name,
        })
        result["added"] += 1
        progress(int(100 * (index + 1) / max(1, len(files))), f"{index + 1}/{len(files)}")
    return result
