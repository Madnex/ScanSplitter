"""REST endpoints for the dataset-management developer surface (``/api/datasets``).

Every route 404s unless ``SCANSPLITTER_DATASETS=1`` and 403s outside local mode. Handlers
are sync ``def`` on purpose (SQLite and image work are blocking).
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any, Literal

from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.responses import FileResponse, Response
from pydantic import BaseModel, ConfigDict, Field

from . import datasets
from .datasets import export as ds_export
from .datasets import images, imports, prelabel, splits
from .datasets.catalog import (
    LABEL_STATUSES,
    TIERS,
    Catalog,
    CatalogError,
    LockedError,
    NotFoundError,
    get_catalog,
    validate_rect,
)
from .jobs import submit_job


def _require_datasets() -> None:
    if not datasets.is_enabled():
        raise HTTPException(status_code=404, detail="Dataset management is disabled")
    if os.environ.get("SCANSPLITTER_LOCAL_MODE", "1") == "0":
        raise HTTPException(status_code=403, detail="Dataset management requires local mode")


router = APIRouter(prefix="/api/datasets", dependencies=[Depends(_require_datasets)])


def _catalog() -> Catalog:
    return get_catalog()


def _guard(call):
    """Translate catalog errors into HTTP errors."""
    try:
        return call()
    except NotFoundError as error:
        raise HTTPException(status_code=404, detail=str(error)) from error
    except LockedError as error:
        raise HTTPException(status_code=423, detail=str(error)) from error
    except ds_export.ExportBlocked as error:
        raise HTTPException(status_code=409, detail={
            "message": str(error), "blockers": error.blockers}) from error
    except ds_export.ExportUnavailable as error:
        raise HTTPException(status_code=501, detail=str(error)) from error
    except prelabel.PrivacyError as error:
        raise HTTPException(status_code=403, detail=str(error)) from error
    except CatalogError as error:
        raise HTTPException(status_code=400, detail=str(error)) from error


class Filters(BaseModel):
    source: str | None = None
    privacy: str | None = None
    tier: str | None = None
    status: str | None = None
    tag: str | None = None
    group: str | None = None
    dmin: float | None = None
    dmax: float | None = None
    q: str | None = None


def _filters(
    source: str | None = None, privacy: str | None = None, tier: str | None = None,
    status: str | None = None, tag: str | None = None, group: str | None = None,
    dmin: float | None = None, dmax: float | None = None, q: str | None = None,
) -> dict[str, Any]:
    return {k: v for k, v in dict(
        source=source, privacy=privacy, tier=tier, status=status,
        tag=[t for t in tag.split(",") if t] if tag else None, group=group, dmin=dmin,
        dmax=dmax, q=q).items() if v not in (None, "")}


@router.get("/status")
def status() -> dict[str, Any]:
    catalog = _catalog()
    return {"enabled": True, "schema_version": catalog.schema_version(),
            "root": str(catalog.root), "locks": catalog.get_locks(),
            "openrouter_configured": prelabel.is_openrouter_configured()}


@router.get("/overview")
def overview() -> dict[str, Any]:
    return _catalog().stats()


@router.get("/items")
def list_items(
    filters: dict = Depends(_filters), sort: str = "disagreement",
    offset: int = Query(0, ge=0), limit: int = Query(100, ge=1, le=1000),
) -> dict[str, Any]:
    return _catalog().list_items(filters, sort, offset, limit)


@router.get("/items/ids")
def item_ids(filters: dict = Depends(_filters), sort: str = "disagreement") -> dict[str, Any]:
    ids = _catalog().item_ids(filters, sort)
    return {"ids": ids, "total": len(ids)}


@router.get("/items/{item_id}")
def get_item(item_id: str) -> dict[str, Any]:
    item = _guard(lambda: _catalog().get_item(item_id))
    item.pop("file", None)  # server paths stay server-side
    return item


class NegativeModel(BaseModel):
    kind: Literal["ghost", "border", "empty_sleeve", "other"]
    rect: list[float] = Field(min_length=5, max_length=5)


class LabelPatch(BaseModel):
    model_config = ConfigDict(allow_inf_nan=False)
    gt_rects: list[list[float]] | None = None
    negatives: list[NegativeModel] | None = None
    tags: list[str] | None = None
    notes: str | None = None
    label_status: Literal["gold", "rejected", "unlabeled", "prelabeled"] | None = None
    allow_empty: bool = False


@router.patch("/items/{item_id}")
def patch_item(item_id: str, patch: LabelPatch) -> dict[str, Any]:
    item = _guard(lambda: _catalog().update_labels(
        item_id, gt_rects=patch.gt_rects,
        negatives=[n.model_dump() for n in patch.negatives] if patch.negatives is not None
        else None,
        tags=patch.tags, notes=patch.notes, label_status=patch.label_status,
        allow_empty=patch.allow_empty))
    item.pop("file", None)
    return item


class BulkRequest(BaseModel):
    ids: list[str] = Field(max_length=20000)
    action: Literal["add_tags", "remove_tags", "reject", "unreject", "set_group"]
    value: Any = None


@router.post("/items/bulk")
def bulk(request: BulkRequest) -> dict[str, Any]:
    changed = _guard(lambda: _catalog().bulk_update(request.ids, request.action, request.value))
    return {"changed": changed}


@router.get("/thumb/{item_id}")
def thumb(item_id: str) -> Response:
    return _image(item_id, "thumbs")


@router.get("/preview/{item_id}")
def preview(item_id: str) -> Response:
    return _image(item_id, "previews")


def _image(item_id: str, kind: str) -> Response:
    catalog = _catalog()
    item = _guard(lambda: catalog.get_item(item_id))
    try:
        path = _guard(lambda: images.cached_image(catalog, item, kind))
    except HTTPException:
        raise
    except (OSError, ValueError) as error:
        raise HTTPException(status_code=404, detail="Image unavailable") from error
    return FileResponse(path, media_type="image/jpeg",
                        headers={"Cache-Control": "private, max-age=86400"})


class EdgeRequest(BaseModel):
    model_config = ConfigDict(allow_inf_nan=False)
    rects: list[list[float]] = Field(max_length=12)


@router.post("/items/{item_id}/edge-strip")
def edge_strip(item_id: str, request: EdgeRequest) -> Response:
    catalog = _catalog()
    item = _guard(lambda: catalog.get_item(item_id))
    rects = _guard(lambda: [validate_rect(r) for r in request.rects])
    data = _guard(lambda: images.edge_strip(catalog, item, rects))
    return Response(data, media_type="image/jpeg")


# --- groups, tiers, locks ---------------------------------------------------------


@router.get("/groups")
def groups() -> dict[str, Any]:
    catalog = _catalog()
    return {"groups": catalog.groups(), "locks": catalog.get_locks(),
            "problems": catalog.check_integrity()}


class GroupTier(BaseModel):
    tier: Literal["unassigned", "dev", "gate", "sealed"]


@router.post("/groups/{group:path}/tier")
def set_group_tier(group: str, body: GroupTier) -> dict[str, Any]:
    moved = _guard(lambda: _catalog().set_group_tier(group, body.tier))
    return {"moved": moved, "group": group, "tier": body.tier}


@router.get("/split/suggest")
def suggest_split() -> dict[str, Any]:
    return splits.suggest_split(_catalog())


class LockRequest(BaseModel):
    tier: Literal["gate", "sealed"]
    locked: bool
    confirm: bool = False
    reason: str = ""


@router.post("/locks")
def set_lock(body: LockRequest) -> dict[str, Any]:
    catalog = _catalog()
    _guard(lambda: catalog.set_lock(body.tier, body.locked, body.confirm, body.reason))
    return {"locks": catalog.get_locks()}


@router.get("/events")
def events(limit: int = Query(100, ge=1, le=1000), item_id: str | None = None) -> dict:
    return {"events": _catalog().events(limit, item_id)}


# --- jobs: import and pre-label ---------------------------------------------------


class ImportRequest(BaseModel):
    kind: Literal["pool", "benchmark", "projects", "folder"]
    path: str | None = None  # folder import
    project_id: str | None = None
    group: str | None = None


@router.post("/import", status_code=202)
def start_import(request: ImportRequest) -> dict[str, str]:
    catalog = _catalog()
    if request.kind == "folder" and not request.path:
        raise HTTPException(status_code=400, detail="folder import needs a path")

    def worker(progress, cancelled) -> dict[str, Any]:
        if request.kind == "pool":
            return imports.import_pool(catalog, progress, cancelled)
        if request.kind == "benchmark":
            return imports.import_benchmark(catalog, None, progress, cancelled)
        if request.kind == "projects":
            return imports.import_projects(catalog, request.project_id, progress, cancelled)
        return imports.import_folder(
            catalog, Path(request.path or ""), request.group, progress, cancelled)

    return {"job_id": submit_job(f"dataset-import-{request.kind}", "datasets", worker).job_id}


class PrelabelRequest(BaseModel):
    ids: list[str] | None = None
    filters: dict[str, Any] | None = None
    detectors: list[Literal["v7", "v5", "vlm", "gridzoom"]] = ["v7", "v5"]
    opt_in_private: bool = False
    confirm_vlm_count: int | None = None
    gridzoom_preset: str | None = None  # model preset id for the gridzoom detector


def _target_ids(request: PrelabelRequest) -> list[str]:
    if request.ids is not None:
        return request.ids
    return _catalog().item_ids(request.filters or {}, "id", limit=20000)


def _external(request: PrelabelRequest) -> list[str]:
    return [d for d in prelabel.EXTERNAL_DETECTORS if d in request.detectors]


@router.post("/prelabel/plan")
def prelabel_plan(request: PrelabelRequest) -> dict[str, Any]:
    ids = _target_ids(request)
    external = _external(request)
    _guard(lambda: prelabel.check_preset(request.gridzoom_preset))
    plan = _guard(lambda: prelabel.vlm_plan(
        _catalog(), ids, request.opt_in_private, tuple(external) or ("vlm",),
        request.gridzoom_preset))
    return {"items": len(ids), "detectors": request.detectors, "vlm": plan,
            "uses_vlm": bool(external)}


@router.post("/prelabel", status_code=202)
def start_prelabel(request: PrelabelRequest) -> dict[str, str]:
    catalog = _catalog()
    ids = _target_ids(request)
    if not ids:
        raise HTTPException(status_code=400, detail="no items selected")
    _guard(lambda: prelabel.check_preset(request.gridzoom_preset))
    external = _external(request)
    if external:
        plan = _guard(lambda: prelabel.vlm_plan(
            catalog, ids, request.opt_in_private, tuple(external), request.gridzoom_preset))
        if not plan["configured"]:
            raise HTTPException(status_code=400, detail="OPENROUTER_API_KEY is not configured")
        if request.confirm_vlm_count != plan["eligible"]:
            raise HTTPException(status_code=409, detail={
                "message": "VLM run needs confirmation of the image count",
                "plan": plan})

    def worker(progress, cancelled) -> dict[str, Any]:
        return prelabel.run_prelabel(
            catalog, ids, list(request.detectors), request.opt_in_private,
            request.confirm_vlm_count, progress, cancelled, request.gridzoom_preset)

    return {"job_id": submit_job("dataset-prelabel", "datasets", worker).job_id}


# --- export -----------------------------------------------------------------------


class ExportRequest(BaseModel):
    include_silver: bool = False
    confirm: bool = False


@router.post("/export/dry-run")
def export_dry_run(request: ExportRequest) -> dict[str, Any]:
    return _guard(lambda: ds_export.plan_export(_catalog(), request.include_silver))


@router.post("/export")
def export_manifest(request: ExportRequest) -> dict[str, Any]:
    return _guard(lambda: ds_export.write_export(
        _catalog(), request.include_silver, request.confirm))


__all__ = ["router", "LABEL_STATUSES", "TIERS"]
