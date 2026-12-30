"""Tests for the persistent-projects backend.

Detection runs in-process. Remote detector calls are replaced with test doubles
or exercised only through their missing-configuration path, so this suite never
uses the network. Confidence evaluation is provided by a spec-faithful in-test
placeholder injected into ``sys.modules`` so the review-status logic is
exercised deterministically and independently of the parallel ``confidence``
module.
"""

import io
import json
import sys
import time
import types
import zipfile
from dataclasses import dataclass

import piexif
import pymupdf as fitz
import pytest
from fastapi.testclient import TestClient
from PIL import Image

from scansplitter import projects
from scansplitter.api import app

client = TestClient(app)


# --- Fixtures ---------------------------------------------------------------


@pytest.fixture(autouse=True)
def data_dir(tmp_path, monkeypatch):
    """Point the project store at an isolated temp data directory."""
    monkeypatch.setenv("SCANSPLITTER_DATA_DIR", str(tmp_path))
    # Drop any cached store so the new root takes effect.
    projects._stores.clear()
    yield tmp_path
    projects._stores.clear()


@dataclass(frozen=True)
class _Flag:
    code: str
    box_id: str | None
    message: str


def _install_confidence(monkeypatch, evaluate):
    """Inject a placeholder ``scansplitter.confidence`` module."""
    module = types.ModuleType("scansplitter.confidence")
    module.Flag = _Flag
    module.evaluate_scan = evaluate
    monkeypatch.setitem(sys.modules, "scansplitter.confidence", module)


def _spec_evaluate(boxes, image_width, image_height):
    """A minimal, spec-faithful confidence evaluation used by most tests."""
    flags = []
    if not boxes:
        flags.append(_Flag("no_boxes", None, "No boxes detected"))
    margin = 0.005 * min(image_width, image_height)
    for box in boxes:
        left = box["x"] - box["width"] / 2
        right = box["x"] + box["width"] / 2
        top = box["y"] - box["height"] / 2
        bottom = box["y"] + box["height"] / 2
        if (
            left <= margin
            or top <= margin
            or right >= image_width - margin
            or bottom >= image_height - margin
        ):
            flags.append(_Flag("touches_edge", box["id"], "Box touches an edge"))
    return flags


# --- Image helpers ----------------------------------------------------------


def _solid_png(color=(240, 240, 240), size=(200, 160)) -> bytes:
    buffer = io.BytesIO()
    Image.new("RGB", size, color).save(buffer, format="PNG")
    return buffer.getvalue()


def _photo_png(size=(800, 600)) -> bytes:
    """A white page with one clearly separated dark rectangle."""
    img = Image.new("RGB", size, (255, 255, 255))
    from PIL import ImageDraw

    draw = ImageDraw.Draw(img)
    draw.rectangle([200, 150, 600, 450], fill=(30, 30, 30))
    buffer = io.BytesIO()
    img.save(buffer, format="PNG")
    return buffer.getvalue()


def _two_page_pdf() -> bytes:
    doc = fitz.open()
    for _ in range(2):
        page = doc.new_page(width=300, height=240)
        page.draw_rect(fitz.Rect(60, 60, 240, 180), fill=(0.1, 0.1, 0.1))
    return doc.tobytes()


def _wait_for_job(job_id: str) -> dict:
    deadline = time.monotonic() + 20
    while time.monotonic() < deadline:
        response = client.get(f"/api/jobs/{job_id}")
        assert response.status_code == 200, response.text
        job = response.json()
        if job["status"] in {"succeeded", "failed", "cancelled"}:
            return job
        time.sleep(0.02)
    pytest.fail(f"job {job_id} did not finish")


def _create_project(name="Shoebox 1975", detection_mode="scansplitterv3") -> dict:
    response = client.post("/api/projects", json={"name": name})
    assert response.status_code == 200, response.text
    project = response.json()
    if detection_mode is not None:
        response = client.patch(
            f"/api/projects/{project['id']}",
            json={"settings": {"detection_mode": detection_mode}},
        )
        assert response.status_code == 200, response.text
        project = response.json()
    return project


def test_project_album_detection_uses_saved_layout(monkeypatch):
    received_layout = None

    def fake_detect(_image, layout):
        nonlocal received_layout
        received_layout = layout
        return []

    monkeypatch.setattr(projects, "detect_album_pages", fake_detect)
    projects._detect(
        Image.new("RGB", (80, 60)),
        {"detection_mode": "album-splitter", "album_layout": "spread"},
    )

    assert received_layout == "spread"
    assert (
        projects._effective_edge_cleanup_mode(
            {"detection_mode": "album-splitter"}, {"edge_cleanup_mode": "tight"}
        )
        == "off"
    )


def test_project_openrouter_detection_uses_saved_area_limits(monkeypatch):
    received = None

    def fake_detect(_image, **kwargs):
        nonlocal received
        received = kwargs
        return []

    monkeypatch.setattr(projects, "detect_photos_openrouter", fake_detect)
    projects._detect(
        Image.new("RGB", (80, 60)),
        {
            "detection_mode": "openrouter",
            "min_area_ratio": 3.0,
            "max_area_ratio": 70.0,
        },
    )

    assert received == {"min_area_ratio": 0.03, "max_area_ratio": 0.7}


# --- CRUD -------------------------------------------------------------------


def test_project_crud():
    created = _create_project("My Project", detection_mode=None)
    pid = created["id"]
    assert created["version"] == 2
    assert created["name"] == "My Project"
    assert created["settings"]["detection_mode"] == "scansplitterv8"
    assert created["settings"]["album_layout"] == "auto"
    assert created["settings"]["edge_cleanup_mode"] == "tight"
    assert created["scans"] == []

    # List
    listing = client.get("/api/projects").json()["projects"]
    assert any(p["id"] == pid for p in listing)
    summary = next(p for p in listing if p["id"] == pid)
    assert summary["counts"]["total"] == 0

    # Get
    fetched = client.get(f"/api/projects/{pid}")
    assert fetched.status_code == 200
    assert fetched.json()["id"] == pid

    # Patch name + settings
    patched = client.patch(
        f"/api/projects/{pid}",
        json={
            "name": "Renamed",
            "settings": {"quality": 70, "edge_cleanup_mode": "tight"},
        },
    )
    assert patched.status_code == 200, patched.text
    body = patched.json()
    assert body["name"] == "Renamed"
    assert body["settings"]["quality"] == 70
    assert body["settings"]["edge_cleanup_mode"] == "tight"
    assert "bogus" not in body["settings"]

    invalid = client.patch(
        f"/api/projects/{pid}", json={"settings": {"edge_cleanup_mode": "maximum"}}
    )
    assert invalid.status_code == 400

    retired_detector = client.patch(
        f"/api/projects/{pid}",
        json={"settings": {"detection_mode": "scansplitterv2"}},
    )
    assert retired_detector.status_code == 400

    cloud_detector = client.patch(
        f"/api/projects/{pid}",
        json={"settings": {"detection_mode": "openrouter"}},
    )
    assert cloud_detector.status_code == 200
    assert cloud_detector.json()["settings"]["detection_mode"] == "openrouter"

    # Delete
    assert client.delete(f"/api/projects/{pid}").json() == {"status": "deleted"}
    assert client.get(f"/api/projects/{pid}").status_code == 404


def test_old_manifest_gets_restoration_defaults(data_dir):
    created = _create_project("Legacy")
    pid = created["id"]
    manifest = data_dir / "projects" / pid / "project.json"
    payload = json.loads(manifest.read_text())
    payload["settings"].pop("auto_deskew")
    payload["settings"].pop("edge_cleanup_mode")
    payload["settings"]["edge_cleanup"] = True
    payload["settings"]["remove_dust"] = True
    payload["scans"] = [{
        "id": "a" * 32,
        "boxes": [{
            "id": "legacy-box", "x": 1, "y": 1, "width": 1, "height": 1,
            "angle": 0, "restoration": {"remove_dust": True, "edge_cleanup": False},
        }],
        "metadata": {}, "back_of": None, "ocr_text": "legacy", "ocr_reviewed": True,
    }]
    manifest.write_text(json.dumps(payload))

    fetched = client.get(f"/api/projects/{pid}")
    assert fetched.status_code == 200
    assert fetched.json()["settings"]["auto_deskew"] is False
    assert fetched.json()["settings"]["edge_cleanup_mode"] == "conservative"
    assert fetched.json()["settings"]["restore_color"] is False
    assert "remove_dust" not in fetched.json()["settings"]
    legacy_scan = fetched.json()["scans"][0]
    assert "ocr_text" not in legacy_scan
    assert "ocr_reviewed" not in legacy_scan
    assert "remove_dust" not in legacy_scan["boxes"][0]["restoration"]
    assert legacy_scan["boxes"][0]["restoration"]["edge_cleanup_mode"] == "off"


def test_old_count_mismatch_flag_is_discarded(data_dir):
    created = _create_project("Different page counts")
    pid = created["id"]
    manifest = data_dir / "projects" / pid / "project.json"
    payload = json.loads(manifest.read_text())
    payload["scans"] = [
        {
            "id": "a" * 32,
            "status": "needs_review",
            "flags": [
                {
                    "code": "count_mismatch",
                    "box_id": None,
                    "message": "Only 2 photos found where most scans have 4",
                }
            ],
            "reviewed_at": None,
            "boxes": [],
        }
    ]
    manifest.write_text(json.dumps(payload))

    scan = client.get(f"/api/projects/{pid}").json()["scans"][0]
    assert scan["flags"] == []
    assert scan["status"] == "needs_review"


def test_create_project_requires_name():
    assert client.post("/api/projects", json={"name": "   "}).status_code == 400


# --- Upload -----------------------------------------------------------------


def test_upload_image_and_pdf_expands_pages(monkeypatch):
    _install_confidence(monkeypatch, _spec_evaluate)
    pid = _create_project()["id"]

    response = client.post(
        f"/api/projects/{pid}/scans?detect=false",
        files=[
            ("files", ("holiday.jpg", _photo_png(), "image/jpeg")),
            ("files", ("album.pdf", _two_page_pdf(), "application/pdf")),
        ],
    )
    assert response.status_code == 200, response.text
    scans = response.json()["scans"]
    # 1 image + 2 PDF pages == 3 scans.
    assert len(scans) == 3

    pages = sorted(s["page"] for s in scans if s["page"] is not None)
    assert pages == [1, 2]
    image_scans = [s for s in scans if s["page"] is None]
    assert len(image_scans) == 1
    assert image_scans[0]["original_name"] == "holiday.jpg"
    assert all(s["status"] == "pending" for s in scans)

    # Stored image is retrievable, and a thumbnail is generated on demand.
    sid = scans[0]["id"]
    full = client.get(f"/api/projects/{pid}/scans/{sid}/image")
    assert full.status_code == 200
    assert full.headers["content-type"] in ("image/jpeg", "image/png")

    thumb = client.get(f"/api/projects/{pid}/scans/{sid}/image?thumb=true")
    assert thumb.status_code == 200
    assert Image.open(io.BytesIO(thumb.content)).width <= 320


def test_editor_preview_is_bounded_and_cached(monkeypatch, data_dir):
    monkeypatch.setattr(projects, "_EDITOR_PREVIEW_MAX_DIMENSION", 100)
    pid = _create_project()["id"]
    upload = client.post(
        f"/api/projects/{pid}/scans?detect=false",
        files=[("files", ("large.png", _photo_png(), "image/png"))],
    )
    assert upload.status_code == 200, upload.text
    sid = upload.json()["scans"][0]["id"]

    preview = client.get(f"/api/projects/{pid}/scans/{sid}/image?preview=true")
    assert preview.status_code == 200
    preview_image = Image.open(io.BytesIO(preview.content))
    assert max(preview_image.size) == 100
    assert (data_dir / "projects" / pid / "previews" / f"{sid}.jpg").exists()

    # Preview generation never changes the stored original or its dimensions.
    original = client.get(f"/api/projects/{pid}/scans/{sid}/image")
    assert Image.open(io.BytesIO(original.content)).size == (800, 600)


def test_upload_rejects_unsupported_extension():
    pid = _create_project()["id"]
    response = client.post(
        f"/api/projects/{pid}/scans?detect=false",
        files=[("files", ("notes.txt", b"hello", "text/plain"))],
    )
    assert response.status_code == 400


# --- Detection jobs ---------------------------------------------------------


def test_detect_job_persists_boxes_and_requires_review(monkeypatch):
    # No geometry flags is not proof of correct boundaries: manual review is required.
    _install_confidence(monkeypatch, lambda *a, **k: [])
    pid = _create_project()["id"]

    upload = client.post(
        f"/api/projects/{pid}/scans",
        files=[("files", ("photo.png", _photo_png(), "image/png"))],
    )
    assert upload.status_code == 200, upload.text
    body = upload.json()
    assert len(body["jobs"]) == 1
    assert body["scans"][0]["status"] == "detecting"

    job = _wait_for_job(body["jobs"][0]["job_id"])
    assert job["status"] == "succeeded", job

    scan = client.get(f"/api/projects/{pid}").json()["scans"][0]
    assert scan["status"] == "needs_review"
    assert scan["flags"] == []
    assert scan["detected_count"] == len(scan["boxes"])
    # The rectangle should be found by the default detector.
    assert scan["detected_count"] >= 1


def test_detect_job_flags_route_to_needs_review(monkeypatch):
    # A solid image yields zero boxes -> the spec placeholder flags no_boxes.
    _install_confidence(monkeypatch, _spec_evaluate)
    pid = _create_project()["id"]

    upload = client.post(
        f"/api/projects/{pid}/scans",
        files=[("files", ("blank.png", _solid_png(), "image/png"))],
    )
    job = _wait_for_job(upload.json()["jobs"][0]["job_id"])
    assert job["status"] == "succeeded", job

    scan = client.get(f"/api/projects/{pid}").json()["scans"][0]
    assert scan["status"] == "needs_review"
    assert any(f["code"] == "no_boxes" for f in scan["flags"])
    assert scan["detected_count"] == 0


def test_project_openrouter_missing_key_preserves_structured_job_error(monkeypatch):
    _install_confidence(monkeypatch, _spec_evaluate)
    monkeypatch.delenv("OPENROUTER_API_KEY", raising=False)
    pid = _create_project(detection_mode="openrouter")["id"]
    upload = client.post(
        f"/api/projects/{pid}/scans?detect=false",
        files=[("files", ("photo.png", _photo_png(), "image/png"))],
    )
    sid = upload.json()["scans"][0]["id"]

    submitted = client.post(f"/api/projects/{pid}/scans/{sid}/detect")
    assert submitted.status_code == 202, submitted.text
    job = _wait_for_job(submitted.json()["job_id"])

    assert job["status"] == "failed"
    assert job["error_status"] == 503
    assert job["error_detail"] == "OPENROUTER_API_KEY is not configured"
    scan = client.get(f"/api/projects/{pid}").json()["scans"][0]
    assert scan["status"] == "failed"


def test_project_upload_runs_saved_openrouter_detector_and_persists_boxes(monkeypatch):
    _install_confidence(monkeypatch, _spec_evaluate)
    calls = 0

    def fake_detect(_image, **kwargs):
        nonlocal calls
        calls += 1
        assert kwargs == {"min_area_ratio": 0.02, "max_area_ratio": 0.8}
        return [
            projects.DetectedRegion(
                center=(400.0, 300.0),
                size=(300.0, 200.0),
                angle=0.0,
                area=60_000.0,
                area_ratio=0.125,
                x=250,
                y=200,
                width=300,
                height=200,
            )
        ]

    monkeypatch.setattr(projects, "detect_photos_openrouter", fake_detect)
    pid = _create_project(detection_mode="openrouter")["id"]
    upload = client.post(
        f"/api/projects/{pid}/scans",
        files=[("files", ("photo.png", _photo_png(), "image/png"))],
    )
    job = _wait_for_job(upload.json()["jobs"][0]["job_id"])

    assert job["status"] == "succeeded", job
    assert calls == 1
    scan = client.get(f"/api/projects/{pid}").json()["scans"][0]
    assert scan["status"] == "needs_review"
    assert scan["detected_count"] == 1
    assert len(scan["boxes"]) == 1


def test_detect_pending_retries_needs_review_scan_without_boxes(monkeypatch):
    _install_confidence(monkeypatch, _spec_evaluate)
    pid = _create_project()["id"]

    upload = client.post(
        f"/api/projects/{pid}/scans",
        files=[("files", ("blank.png", _solid_png(), "image/png"))],
    )
    first_job = _wait_for_job(upload.json()["jobs"][0]["job_id"])
    assert first_job["status"] == "succeeded", first_job

    scan = client.get(f"/api/projects/{pid}").json()["scans"][0]
    assert scan["status"] == "needs_review"
    assert scan["boxes"] == []

    retry = client.post(f"/api/projects/{pid}/detect-pending")
    assert retry.status_code == 202, retry.text
    assert [job["scan_id"] for job in retry.json()["jobs"]] == [scan["id"]]
    retried_job = _wait_for_job(retry.json()["jobs"][0]["job_id"])
    assert retried_job["status"] == "succeeded", retried_job


def test_redetect_all_queues_every_scan_and_default_preserves_existing_boxes(monkeypatch):
    _install_confidence(monkeypatch, _spec_evaluate)
    pid = _create_project()["id"]
    upload = client.post(
        f"/api/projects/{pid}/scans?detect=false",
        files=[
            ("files", ("approved.png", _photo_png(), "image/png")),
            ("files", ("review.png", _photo_png(), "image/png")),
            ("files", ("pending.png", _photo_png(), "image/png")),
        ],
    )
    assert upload.status_code == 200, upload.text
    scan_ids = [scan["id"] for scan in upload.json()["scans"]]
    box = {"id": "box", "x": 400, "y": 300, "width": 300, "height": 200, "angle": 0}
    store = projects.get_project_store()
    store.update_scan(pid, scan_ids[0], boxes=[box], status="approved")
    store.update_scan(pid, scan_ids[1], boxes=[box])

    queued: list[str] = []

    def fake_submit(_self, _pid, sid):
        queued.append(sid)
        return f"job-{sid}"

    monkeypatch.setattr(projects.ProjectStore, "submit_detect_job", fake_submit)

    default = client.post(f"/api/projects/{pid}/detect-pending")
    assert default.status_code == 202, default.text
    assert [job["scan_id"] for job in default.json()["jobs"]] == [scan_ids[2]]

    queued.clear()
    forced = client.post(f"/api/projects/{pid}/detect-pending?redetect_all=true")
    assert forced.status_code == 202, forced.text
    assert [job["scan_id"] for job in forced.json()["jobs"]] == scan_ids
    assert queued == scan_ids


# --- PATCH scan re-evaluates flags + approve flow ---------------------------


def test_patch_boxes_reevaluates_flags_and_approve_flow(monkeypatch):
    _install_confidence(monkeypatch, _spec_evaluate)
    pid = _create_project()["id"]
    upload = client.post(
        f"/api/projects/{pid}/scans?detect=false",
        files=[("files", ("photo.png", _photo_png(), "image/png"))],
    )
    sid = upload.json()["scans"][0]["id"]

    # A centered box (well away from edges) -> no flags, but editing returns
    # the scan to needs_review.
    centered = {"id": "b1", "x": 400, "y": 300, "width": 300, "height": 200, "angle": 0}
    resp = client.patch(f"/api/projects/{pid}/scans/{sid}", json={"boxes": [centered]})
    assert resp.status_code == 200, resp.text
    scan = resp.json()
    assert scan["flags"] == []
    assert scan["status"] == "needs_review"
    assert scan["detected_count"] == 1

    # A box touching the left edge -> touches_edge flag appears.
    edge = {"id": "b2", "x": 5, "y": 300, "width": 40, "height": 200, "angle": 0}
    resp = client.patch(f"/api/projects/{pid}/scans/{sid}", json={"boxes": [edge]})
    assert resp.status_code == 200, resp.text
    assert any(f["code"] == "touches_edge" for f in resp.json()["flags"])

    # Approve the scan.
    resp = client.patch(f"/api/projects/{pid}/scans/{sid}", json={"status": "approved"})
    assert resp.status_code == 200, resp.text
    assert resp.json()["status"] == "approved"
    assert resp.json()["reviewed_at"] is not None

    # Client may not set an arbitrary status.
    bad = client.patch(f"/api/projects/{pid}/scans/{sid}", json={"status": "auto_approved"})
    assert bad.status_code == 400


# --- Archival metadata ------------------------------------------------------


def test_single_and_batch_metadata_updates_are_persistent_and_atomic():
    pid = _create_project()["id"]
    upload = client.post(
        f"/api/projects/{pid}/scans?detect=false",
        files=[
            ("files", ("one.png", _photo_png(), "image/png")),
            ("files", ("two.png", _photo_png(), "image/png")),
        ],
    )
    first, second = upload.json()["scans"]
    updated = client.patch(
        f"/api/projects/{pid}/scans/{first['id']}/metadata",
        json={"caption": "  Family picnic  ", "people": ["Ada", "ada", " Bob "]},
    )
    assert updated.status_code == 200, updated.text
    assert updated.json()["metadata"]["people"] == ["Ada", "Bob"]

    batch = client.patch(
        f"/api/projects/{pid}/metadata",
        json={"scan_ids": None, "metadata": {"album": "Shoebox 2"}},
    )
    assert batch.status_code == 200, batch.text
    assert all(scan["metadata"]["album"] == "Shoebox 2" for scan in batch.json()["scans"])
    assert batch.json()["scans"][0]["metadata"]["caption"] == "Family picnic"

    bad = client.patch(
        f"/api/projects/{pid}/metadata",
        json={"scan_ids": [first["id"], "0" * 32], "metadata": {"event": "Changed"}},
    )
    assert bad.status_code == 404
    project = client.get(f"/api/projects/{pid}").json()
    assert all(scan["metadata"]["event"] is None for scan in project["scans"])
    assert project["scans"][1]["id"] == second["id"]


def test_front_back_pairing_and_delete_cleanup():
    pid = _create_project()["id"]
    upload = client.post(
        f"/api/projects/{pid}/scans?detect=false",
        files=[
            ("files", ("front.png", _photo_png(), "image/png")),
            ("files", ("back.png", _photo_png(), "image/png")),
        ],
    ).json()["scans"]
    front, back = upload
    paired = client.post(
        f"/api/projects/{pid}/scans/{front['id']}/pair", json={"back_scan_id": back["id"]}
    )
    assert paired.status_code == 200
    assert client.get(f"/api/projects/{pid}").json()["scans"][1]["back_of"] == front["id"]

    self_pair = client.post(
        f"/api/projects/{pid}/scans/{front['id']}/pair", json={"back_scan_id": front["id"]}
    )
    assert self_pair.status_code == 400

    assert client.delete(f"/api/projects/{pid}/scans/{front['id']}").status_code == 200
    project = client.get(f"/api/projects/{pid}").json()
    assert project["scans"][0]["back_of"] is None


def test_geocode_is_explicit_and_names_provider(monkeypatch):
    class Response:
        def __enter__(self): return self
        def __exit__(self, *args): return None
        def read(self): return b'[{"display_name":"Antwerp, Belgium","lat":"51.2","lon":"4.4"}]'

    monkeypatch.setattr("urllib.request.urlopen", lambda request, timeout: Response())
    response = client.post("/api/geocode", json={"query": "Antwerp"})
    assert response.status_code == 200
    assert response.json()["provider"] == "OpenStreetMap Nominatim"
    assert response.json()["results"][0]["latitude"] == 51.2


def test_project_jpeg_export_embeds_exif_xmp_and_gates_gps(monkeypatch):
    _install_confidence(monkeypatch, lambda *a, **k: [])
    pid = _create_project()["id"]
    upload = client.post(
        f"/api/projects/{pid}/scans?detect=false",
        files=[("files", ("archive.png", _photo_png(), "image/png"))],
    )
    sid = upload.json()["scans"][0]["id"]
    box = {"id": "b1", "x": 400, "y": 300, "width": 300, "height": 200, "angle": 0}
    client.patch(f"/api/projects/{pid}/scans/{sid}", json={"boxes": [box]})
    client.patch(f"/api/projects/{pid}/scans/{sid}", json={"status": "approved"})
    metadata = {
        "date": "1975-06-01", "date_label": "summer 1975", "date_precision": "season",
        "place_name": "Antwerp", "latitude": 51.2194, "longitude": 4.4025,
        "caption": "At the station", "people": ["Ada"], "event": "Visit", "album": "Roll 2",
    }
    assert client.patch(f"/api/projects/{pid}/scans/{sid}/metadata", json=metadata).status_code == 200

    def exported(include_gps):
        started = client.post(f"/api/projects/{pid}/export", json={"format": "jpeg", "include_gps": include_gps})
        job = _wait_for_job(started.json()["job_id"])
        archive = zipfile.ZipFile(io.BytesIO(client.get(job["result"]["download_url"]).content))
        return archive.read(archive.namelist()[0])

    without_gps = exported(False)
    exif = piexif.load(without_gps)
    assert exif["Exif"][piexif.ExifIFD.DateTimeOriginal] == b"1975:06:01 00:00:00"
    assert not exif["GPS"]
    assert b"summer 1975" in without_gps
    assert b"At the station" in without_gps
    assert b"Person: Ada" in without_gps

    with_gps = piexif.load(exported(True))
    assert with_gps["GPS"][piexif.GPSIFD.GPSLatitudeRef] == b"N"
    assert with_gps["GPS"][piexif.GPSIFD.GPSLongitudeRef] == b"E"


# --- Export -----------------------------------------------------------------


def test_export_job_produces_zip_with_expected_names(monkeypatch):
    _install_confidence(monkeypatch, lambda *a, **k: [])
    pid = _create_project()["id"]
    upload = client.post(
        f"/api/projects/{pid}/scans?detect=false",
        files=[("files", ("Vacation.png", _photo_png(), "image/png"))],
    )
    sid = upload.json()["scans"][0]["id"]

    # Two boxes, both approved via auto-approve path -> both exported.
    boxes = [
        {"id": "b1", "x": 250, "y": 200, "width": 200, "height": 150, "angle": 0},
        {"id": "b2", "x": 550, "y": 400, "width": 200, "height": 150, "angle": 0},
    ]
    client.patch(f"/api/projects/{pid}/scans/{sid}", json={"boxes": boxes})
    client.patch(f"/api/projects/{pid}/scans/{sid}", json={"status": "approved"})

    started = client.post(f"/api/projects/{pid}/export", json={"format": "jpeg"})
    assert started.status_code == 202, started.text
    job = _wait_for_job(started.json()["job_id"])
    assert job["status"] == "succeeded", job

    download = client.get(job["result"]["download_url"])
    assert download.status_code == 200
    assert download.headers["content-type"] == "application/zip"
    with zipfile.ZipFile(io.BytesIO(download.content)) as archive:
        names = sorted(archive.namelist())
        assert names == ["Vacation_1.jpg", "Vacation_2.jpg"]
        for name in names:
            assert archive.read(name)


def test_crop_preview_and_per_photo_names_and_captions(monkeypatch):
    _install_confidence(monkeypatch, lambda *a, **k: [])
    monkeypatch.setattr("scansplitter.rendering.auto_rotate", lambda image: (image, 0))
    pid = _create_project()["id"]
    upload = client.post(
        f"/api/projects/{pid}/scans?detect=false",
        files=[("files", ("Vacation.png", _photo_png(), "image/png"))],
    )
    sid = upload.json()["scans"][0]["id"]
    boxes = [
        {
            "id": "b1", "x": 250, "y": 200, "width": 200, "height": 150, "angle": 0,
            "filename": "Kirmes 1952.jpg", "caption": "Kirmes 1952",
            "restoration": {"edge_cleanup_mode": "off"},
        },
        {
            "id": "b2", "x": 400, "y": 300, "width": 600, "height": 500, "angle": 0,
            "restoration": {"edge_cleanup_mode": "off"},
        },
    ]
    updated = client.patch(
        f"/api/projects/{pid}/scans/{sid}", json={"boxes": boxes, "status": "approved"}
    )
    assert updated.status_code == 200, updated.text
    assert updated.json()["boxes"][0]["filename"] == "Kirmes 1952.jpg"
    assert updated.json()["boxes"][0]["caption"] == "Kirmes 1952"
    assert updated.json()["boxes"][0]["restoration"]["edge_cleanup_mode"] == "off"

    renamed = [dict(box) for box in updated.json()["boxes"]]
    renamed[1]["filename"] = "Second photo"
    detail_update = client.patch(
        f"/api/projects/{pid}/scans/{sid}", json={"boxes": renamed}
    )
    assert detail_update.status_code == 200
    assert detail_update.json()["status"] == "approved"
    renamed[1].pop("filename")
    detail_update = client.patch(
        f"/api/projects/{pid}/scans/{sid}", json={"boxes": renamed}
    )
    assert detail_update.json()["status"] == "approved"

    preview = client.get(f"/api/projects/{pid}/scans/{sid}/crops/b1")
    assert preview.status_code == 200
    assert preview.headers["content-type"] == "image/jpeg"
    assert Image.open(io.BytesIO(preview.content)).size == (200, 150)

    sidebar_preview = client.get(f"/api/projects/{pid}/scans/{sid}/crops/b2")
    large_preview = client.get(f"/api/projects/{pid}/scans/{sid}/crops/b2?large=true")
    assert max(Image.open(io.BytesIO(sidebar_preview.content)).size) == 480
    assert Image.open(io.BytesIO(large_preview.content)).size == (600, 500)

    rotated_boxes = detail_update.json()["boxes"]
    rotated_boxes[0]["restoration"] = {
        **rotated_boxes[0]["restoration"], "manual_rotation": 90,
    }
    rotated = client.patch(f"/api/projects/{pid}/scans/{sid}", json={"boxes": rotated_boxes})
    assert rotated.status_code == 200
    assert rotated.json()["status"] == "approved"
    assert rotated.json()["boxes"][0]["restoration"]["manual_rotation"] == 90
    rotated_preview = client.get(f"/api/projects/{pid}/scans/{sid}/crops/b1")
    assert Image.open(io.BytesIO(rotated_preview.content)).size == (150, 200)

    invalid_boxes = rotated.json()["boxes"]
    invalid_boxes[0]["restoration"]["manual_rotation"] = 45
    invalid = client.patch(f"/api/projects/{pid}/scans/{sid}", json={"boxes": invalid_boxes})
    assert invalid.status_code == 400

    client.patch(f"/api/projects/{pid}/scans/{sid}", json={"status": "needs_review"})
    started = client.post(
        f"/api/projects/{pid}/scans/{sid}/export",
        json={"format": "jpeg", "manifest_format": "json"},
    )
    job = _wait_for_job(started.json()["job_id"])
    assert job["status"] == "succeeded", job
    archive = zipfile.ZipFile(io.BytesIO(client.get(job["result"]["download_url"]).content))
    assert "Kirmes_1952.jpg" in archive.namelist()
    assert "Vacation_2.jpg" in archive.namelist()
    assert b"Kirmes 1952" in archive.read("Kirmes_1952.jpg")
    assert Image.open(io.BytesIO(archive.read("Kirmes_1952.jpg"))).size == (150, 200)
    manifest = json.loads(archive.read("digitization-manifest.json"))
    first = next(record for record in manifest if record["box_id"] == "b1")
    second = next(record for record in manifest if record["box_id"] == "b2")
    assert first["metadata"]["caption"] == "Kirmes 1952"
    assert first["restoration"]["edge_cleanup_mode"] == "off"
    assert first["restoration"]["manual_rotation"] == 90
    assert second["metadata"]["caption"] is None


def test_restoration_preview_job_returns_inline_jpeg(monkeypatch):
    _install_confidence(monkeypatch, lambda *a, **k: [])
    pid = _create_project()["id"]
    upload = client.post(
        f"/api/projects/{pid}/scans?detect=false",
        files=[("files", ("tilted.png", _photo_png(), "image/png"))],
    )
    sid = upload.json()["scans"][0]["id"]
    box = {"id": "photo-1", "x": 400, "y": 300, "width": 400, "height": 300, "angle": 0}
    client.patch(f"/api/projects/{pid}/scans/{sid}", json={"boxes": [box]})

    started = client.post(
        f"/api/projects/{pid}/scans/{sid}/restoration-preview",
        json={"box_id": "photo-1"},
    )
    assert started.status_code == 202
    job = _wait_for_job(started.json()["job_id"])
    assert job["status"] == "succeeded", job
    assert "detail" in job["result"]
    download = client.get(job["result"]["download_url"])
    assert download.headers["content-type"] == "image/jpeg"
    assert download.headers["content-disposition"].startswith("inline;")
    assert Image.open(io.BytesIO(download.content)).format == "JPEG"


def test_phase4_export_adds_master_folders_and_manifests(monkeypatch):
    _install_confidence(monkeypatch, lambda *a, **k: [])
    pid = _create_project()["id"]
    scan = client.post(
        f"/api/projects/{pid}/scans?detect=false",
        files=[("files", ("archive.png", _photo_png(), "image/png"))],
    ).json()["scans"][0]
    box = {"id": "b1", "x": 400, "y": 300, "width": 300, "height": 200, "angle": 0}
    client.patch(f"/api/projects/{pid}/scans/{scan['id']}", json={"boxes": [box]})
    client.patch(f"/api/projects/{pid}/scans/{scan['id']}", json={"status": "approved"})
    client.patch(
        f"/api/projects/{pid}/scans/{scan['id']}/metadata",
        json={"date": "1975-01-01", "date_precision": "year", "album": "Family", "event": "Picnic"},
    )
    started = client.post(
        f"/api/projects/{pid}/export",
        json={"master_format": "tiff", "organize_folders": True, "manifest_format": "both"},
    )
    job = _wait_for_job(started.json()["job_id"])
    archive = zipfile.ZipFile(io.BytesIO(client.get(job["result"]["download_url"]).content))
    names = archive.namelist()
    assert "Family/1975/Picnic/archive_1.jpg" in names
    assert "masters/Family/1975/Picnic/archive_1.tif" in names
    assert "digitization-manifest.json" in names
    assert "digitization-manifest.csv" in names
    manifest = json.loads(archive.read("digitization-manifest.json"))
    assert manifest[0]["box_id"] == "b1"
    assert len(manifest[0]["sha256"]) == 64


def test_watched_folder_delivery_writes_canonical_artifacts(monkeypatch, tmp_path):
    _install_confidence(monkeypatch, lambda *a, **k: [])
    pid = _create_project()["id"]
    scan = client.post(
        f"/api/projects/{pid}/scans?detect=false",
        files=[("files", ("one.png", _photo_png(), "image/png"))],
    ).json()["scans"][0]
    box = {"id": "b1", "x": 400, "y": 300, "width": 300, "height": 200, "angle": 0}
    client.patch(f"/api/projects/{pid}/scans/{scan['id']}", json={"boxes": [box]})
    client.patch(f"/api/projects/{pid}/scans/{scan['id']}", json={"status": "approved"})
    client.patch(f"/api/projects/{pid}", json={"settings": {"format": "png", "quality": 73}})
    destination = tmp_path / "watched"
    destination.mkdir()
    started = client.post(
        f"/api/projects/{pid}/deliver",
        json={"target": "folder", "destination": str(destination)},
    )
    job = _wait_for_job(started.json()["job_id"])
    assert job["status"] == "succeeded", job
    assert (destination / "Unsorted" / "one_1.png").exists()
    assert (destination / "digitization-manifest.json").exists()


def test_delivery_validation_and_overwrite(monkeypatch, tmp_path):
    _install_confidence(monkeypatch, lambda *a, **k: [])
    pid = _create_project()["id"]
    assert client.post(
        f"/api/projects/{pid}/deliver", json={"target": "folder", "destination": ""}
    ).status_code == 400
    assert client.post(
        f"/api/projects/{pid}/deliver",
        json={"target": "folder", "destination": str(tmp_path / "missing")},
    ).status_code == 400

    scan = client.post(
        f"/api/projects/{pid}/scans?detect=false",
        files=[("files", ("one.png", _photo_png(), "image/png"))],
    ).json()["scans"][0]
    box = {"id": "b1", "x": 400, "y": 300, "width": 300, "height": 200, "angle": 0}
    client.patch(f"/api/projects/{pid}/scans/{scan['id']}", json={"boxes": [box]})
    client.patch(f"/api/projects/{pid}/scans/{scan['id']}", json={"status": "approved"})
    destination = tmp_path / "watched"
    destination.mkdir()
    first = client.post(
        f"/api/projects/{pid}/deliver",
        json={"target": "folder", "destination": str(destination)},
    )
    assert _wait_for_job(first.json()["job_id"])["status"] == "succeeded"
    conflict = client.post(
        f"/api/projects/{pid}/deliver",
        json={"target": "folder", "destination": str(destination)},
    )
    resumed = _wait_for_job(conflict.json()["job_id"])
    assert resumed["status"] == "succeeded"
    assert resumed["result"]["resumed"] > 0
    overwrite = client.post(
        f"/api/projects/{pid}/deliver",
        json={"target": "folder", "destination": str(destination), "overwrite": True},
    )
    assert _wait_for_job(overwrite.json()["job_id"])["status"] == "succeeded"


def test_export_privacy_folders_and_non_jpeg_metadata(monkeypatch):
    _install_confidence(monkeypatch, lambda *a, **k: [])
    pid = _create_project()["id"]
    scan = client.post(
        f"/api/projects/{pid}/scans?detect=false",
        files=[("files", ("archive.png", _photo_png(), "image/png"))],
    ).json()["scans"][0]
    box = {"id": "b1", "x": 400, "y": 300, "width": 300, "height": 200, "angle": 0}
    client.patch(f"/api/projects/{pid}/scans/{scan['id']}", json={"boxes": [box]})
    client.patch(f"/api/projects/{pid}/scans/{scan['id']}", json={"status": "approved"})
    client.patch(
        f"/api/projects/{pid}/scans/{scan['id']}/metadata",
        json={
            "date": "1975-06-01",
            "latitude": 51.2,
            "longitude": 4.4,
            "caption": "Station",
            "album": "St. Petersburg 1987",
        },
    )
    client.patch(
        f"/api/projects/{pid}",
        json={"settings": {"include_gps": True}},
    )

    def export(**options):
        started = client.post(f"/api/projects/{pid}/export", json=options)
        assert started.status_code == 202, started.text
        job = _wait_for_job(started.json()["job_id"])
        assert job["status"] == "succeeded", job
        return zipfile.ZipFile(io.BytesIO(client.get(job["result"]["download_url"]).content))

    without_gps = export(
        format="png", master_format="tiff", organize_folders=True, manifest_format="json"
    )
    manifest = json.loads(without_gps.read("digitization-manifest.json"))[0]
    assert "latitude" not in manifest["metadata"]
    assert "longitude" not in manifest["metadata"]
    png_name = "St._Petersburg_1987/1975/archive_1.png"
    assert png_name in without_gps.namelist()
    png = Image.open(io.BytesIO(without_gps.read(png_name)))
    assert png.getexif().get_ifd(34665)[piexif.ExifIFD.DateTimeOriginal] == "1975:06:01 00:00:00"
    assert "Station" in png.info["XML:com.adobe.xmp"]
    assert not png.getexif().get_ifd(34853)

    tiff_bytes = without_gps.read("masters/St._Petersburg_1987/1975/archive_1.tif")
    tiff = Image.open(io.BytesIO(tiff_bytes))
    assert tiff.getexif().get_ifd(34665)[piexif.ExifIFD.DateTimeOriginal] == "1975:06:01 00:00:00"
    assert b"Station" in tiff.tag_v2[700]

    with_gps = export(include_gps=True, manifest_format="json")
    metadata = json.loads(with_gps.read("digitization-manifest.json"))[0]["metadata"]
    assert metadata["latitude"] == 51.2
    assert metadata["longitude"] == 4.4


def test_settings_and_export_artifact_enums_are_lowercase_only():
    pid = _create_project()["id"]
    response = client.patch(
        f"/api/projects/{pid}", json={"settings": {"master_format": "TIFF"}}
    )
    assert response.status_code == 400
    assert client.post(
        f"/api/projects/{pid}/export", json={"manifest_format": "JSON"}
    ).status_code == 400


# --- Path safety ------------------------------------------------------------


def test_project_id_traversal_is_rejected(data_dir):
    # A traversal attempt must 404 without touching the filesystem outside the
    # data dir. Starlette percent-decodes "%2e%2e%2fx" into "../x" only after
    # routing, so the id validator (hex only) rejects it before any path is
    # built. Uploading to such an id must likewise 404.
    for pid in ("%2e%2e%2fx", "not-hex-id", "0" * 31):
        assert client.get(f"/api/projects/{pid}").status_code == 404
        assert (
            client.post(
                f"/api/projects/{pid}/scans?detect=false",
                files=[("files", ("x.png", _solid_png(), "image/png"))],
            ).status_code
            == 404
        )

    # No stray files/dirs escaped the projects root (which stays empty).
    assert list((data_dir / "projects").glob("*")) == []
    assert not (data_dir.parent / "x").exists()


def test_unknown_project_returns_404():
    assert client.get(f"/api/projects/{'0' * 32}").status_code == 404
    assert client.delete(f"/api/projects/{'0' * 32}").status_code in (200, 404)


if __name__ == "__main__":
    raise SystemExit(pytest.main([__file__, "-v"]))


def test_per_photo_dates_override_the_scan_date(monkeypatch):
    _install_confidence(monkeypatch, lambda *a, **k: [])
    pid = _create_project()["id"]
    sid = client.post(
        f"/api/projects/{pid}/scans?detect=false",
        files=[("files", ("page.png", _photo_png(), "image/png"))],
    ).json()["scans"][0]["id"]
    url = f"/api/projects/{pid}/scans/{sid}"
    base = {"y": 300, "width": 200, "height": 150, "angle": 0}
    boxes = [
        {**base, "id": "b1", "x": 200},
        {**base, "id": "b2", "x": 500, "date": "1952-06-01", "date_precision": "season"},
    ]
    client.patch(f"{url}/metadata", json={"date": "1980-01-01", "date_precision": "circa", "date_label": "circa 1980"})
    assert client.patch(url, json={"boxes": [boxes[0]], "status": "approved"}).status_code == 200
    client.patch(url, json={"boxes": boxes, "status": "approved"})
    # Changing only a date is descriptive, so the approval stays.
    boxes[1]["date"] = "1953-06-01"
    updated = client.patch(url, json={"boxes": boxes}).json()
    assert updated["status"] == "approved"
    assert updated["boxes"][1]["date"] == "1953-06-01"
    assert "date" not in updated["boxes"][0]

    started = client.post(f"/api/projects/{pid}/export", json={
        "format": "jpeg", "organize_folders": True, "manifest_format": "json", "master_format": "png",
    })
    job = _wait_for_job(started.json()["job_id"])
    archive = zipfile.ZipFile(io.BytesIO(client.get(job["result"]["download_url"]).content))
    assert {"1980/page_1.jpg", "1953/page_2.jpg", "masters/1953/page_2.png"} <= set(archive.namelist())

    def taken(payload):
        return piexif.load(payload)["Exif"][piexif.ExifIFD.DateTimeOriginal]

    assert taken(archive.read("1980/page_1.jpg")) == b"1980:01:01 00:00:00"
    assert taken(archive.read("1953/page_2.jpg")) == b"1953:06:01 00:00:00"
    assert b"circa 1980" not in archive.read("1953/page_2.jpg")
    records = {r["box_id"]: r["metadata"] for r in json.loads(archive.read("digitization-manifest.json"))}
    assert records["b2"]["date_precision"] == "season"
    assert records["b2"]["date_label"] is None

    single = client.get(f"{url}/photos/b2/download?format=jpeg&include_gps=false")
    assert taken(single.content) == b"1953:06:01 00:00:00"


@pytest.mark.parametrize("fields", [{"date": "June 1952"}, {"date": "1952-02-30"}, {"date": 1952},
                                    {"date": "1952-01-01", "date_precision": "decade"}])
def test_invalid_per_photo_date_is_rejected(monkeypatch, fields):
    _install_confidence(monkeypatch, lambda *a, **k: [])
    pid = _create_project()["id"]
    sid = client.post(
        f"/api/projects/{pid}/scans?detect=false",
        files=[("files", ("page.png", _photo_png(), "image/png"))],
    ).json()["scans"][0]["id"]
    box = {"id": "b1", "x": 400, "y": 300, "width": 200, "height": 150, "angle": 0, **fields}
    assert client.patch(f"/api/projects/{pid}/scans/{sid}", json={"boxes": [box]}).status_code == 400
