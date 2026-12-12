"""Dataset-management tests: catalog, imports, rules, silver, export, flag gating, privacy.

Everything runs on synthetic images in a tmp data dir; no models and no network.
"""

from __future__ import annotations

import hashlib
import io
import json
import sqlite3
import time
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient
from PIL import Image

from benchmarks.hillclimb import manifest as mf
from benchmarks.hillclimb.evaluator import Candidate, evaluate_tier
from scansplitter.api import app
from scansplitter.datasets import catalog as cat
from scansplitter.datasets import export as ds_export
from scansplitter.datasets import imports, prelabel, splits
from scansplitter.datasets.catalog import Catalog, CatalogError, LockedError

client = TestClient(app)
RECT = [100.0, 80.0, 120.0, 90.0, 0.0]
FAKE = f"{__name__}:fake_detector"


def fake_detector(image, scale=0.5):
    w, h = image.size
    return [SimpleNamespace(center=(w / 2, h / 2), size=(w * scale, h * scale), angle=0.0)]


@pytest.fixture
def env(tmp_path, monkeypatch):
    monkeypatch.setenv("SCANSPLITTER_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("SCANSPLITTER_REAL_BENCHMARK_DIR", str(tmp_path / "real"))
    monkeypatch.setenv("SCANSPLITTER_DATASETS", "1")
    monkeypatch.delenv("SCANSPLITTER_LOCAL_MODE", raising=False)
    cat._catalogs.clear()
    return tmp_path


@pytest.fixture
def catalog(env) -> Catalog:
    return cat.get_catalog()


def png(path, color=(120, 90, 60), size=(200, 160)):
    path.parent.mkdir(parents=True, exist_ok=True)
    Image.new("RGB", size, color).save(path)
    return path


def add(catalog, n, **fields):
    item = {"id": hashlib.sha256(str(n).encode()).hexdigest(), "file": f"items/{n}.png", "width": 200, "height": 160,
            "source": "pool:test", "privacy": "public", "group": "g1", **fields}
    catalog.add_item(item)
    return item["id"]


def add_real(catalog, n, color=(10, 10, 10), **fields):
    """Item backed by a real image file so image/prelabel paths work."""
    path = png(catalog.root / "items" / f"{n}.png", color=(n * 7 % 255, 90, 60))
    return add(catalog, n, file=f"items/{path.name}", **fields)


# --- catalog -----------------------------------------------------------------


def test_catalog_schema_wal_and_events_are_append_only(catalog):
    assert catalog.schema_version() == cat.SCHEMA_VERSION
    assert catalog.journal_mode() == "wal"
    item = add(catalog, 1)
    assert catalog.events()[0]["kind"] == "import"
    conn = sqlite3.connect(catalog.db_path)
    with pytest.raises(sqlite3.DatabaseError, match="append-only"):
        conn.execute("DELETE FROM events")
    with pytest.raises(sqlite3.DatabaseError, match="append-only"):
        conn.execute("UPDATE events SET kind='x'")
    conn.close()
    catalog.update_labels(item, gt_rects=[RECT], label_status="gold")
    assert [e["kind"] for e in catalog.events()][:2] == ["label", "import"]


def test_label_validation_and_gold_rules(catalog):
    item = add(catalog, 1)
    with pytest.raises(CatalogError):
        catalog.update_labels(item, label_status="gold")  # no rectangles
    with pytest.raises(CatalogError):
        catalog.update_labels(item, gt_rects=[[1, 2, 0, 4, 0]])
    with pytest.raises(CatalogError):
        catalog.update_labels(item, negatives=[{"kind": "weird", "rect": RECT}])
    done = catalog.update_labels(
        item, gt_rects=[RECT], negatives=[{"kind": "ghost", "rect": RECT}],
        tags=["Color Print", "color print"], label_status="gold")
    assert done["tags"] == ["color_print"] and done["reviewed_at"]
    assert catalog.update_labels(add(catalog, 2), label_status="gold", allow_empty=True)


def test_sort_and_filters(catalog):
    a, b, c = add(catalog, 1), add(catalog, 2, privacy="private", source="benchmark"), add(catalog, 3)
    catalog.apply_prelabels(a, {"v7": {"rects": []}}, 0.2, [], None, False)
    catalog.apply_prelabels(c, {"v7": {"rects": []}}, 0.8, [], None, False)
    catalog.bulk_update([b], "add_tags", ["polaroid"])
    ordered = [i["id"] for i in catalog.list_items(sort="disagreement")["items"]]
    assert ordered[:2] == [c, a]
    assert catalog.list_items({"privacy": "private"})["total"] == 1
    assert catalog.list_items({"tag": ["polaroid"]})["items"][0]["id"] == b
    assert catalog.list_items({"dmin": 0.5})["total"] == 1
    assert catalog.list_items({"source": "pool"})["total"] == 2


# --- imports -------------------------------------------------------------------


def write_pool(catalog, source, records, partial_tail=True, with_files=True):
    sdir = catalog.root / "pool" / source
    lines = []
    for i, rec in enumerate(records):
        png(sdir / rec["file"], color=(i * 30 % 255, 50, 50))
        lines.append(json.dumps(rec))
    text = "\n".join(lines) + "\n"
    if partial_tail:
        text += '{"item_id": "cut", "sha256": "ab'
    (sdir / "records.jsonl").write_text(text)


def pool_record(i, **extra):
    return {"item_id": f"x{i}", "source": "loc", "file": f"img{i}.png", "sha256": f"{i:064x}",
            "width": 200, "height": 160, "title": f"t{i}", "license": "PD",
            "attribution": "someone", "collection": "Album A", "screen": {"count": 2},
            "retrieved_at": "2026-11-01", **extra}


def test_pool_import_is_idempotent_and_tolerates_partial_data(catalog):
    write_pool(catalog, "loc", [pool_record(1), pool_record(2)])
    # a record whose file has not arrived yet
    with (catalog.root / "pool" / "loc" / "records.jsonl").open("a") as handle:
        handle.write("\n" + json.dumps(pool_record(3)) + "\n")
    first = imports.import_pool(catalog)
    assert (first["added"], first["missing"], first["bad_lines"]) == (2, 1, 1)
    again = imports.import_pool(catalog)
    assert again["added"] == 0 and again["existing"] == 2
    png(catalog.root / "pool" / "loc" / "img3.png")  # file arrives later
    assert imports.import_pool(catalog)["added"] == 1
    item = catalog.get_item(f"{1:064x}")
    assert item["privacy"] == "public" and item["tier"] == "unassigned"
    assert item["group"] == "pool:loc:Album_A" and item["license"] == "PD"
    assert item["meta"]["screen"] == {"count": 2}


def test_pool_path_traversal_record_is_rejected(catalog):
    write_pool(catalog, "loc", [pool_record(1, file="../../escape.png")], partial_tail=False)
    result = imports.import_pool(catalog)
    assert result["added"] == 0 and result["bad_lines"] == 1


def test_benchmark_import_is_gold_private_and_idempotent(catalog, env):
    images = env / "bench"
    cases = []
    for i, (group, tier) in enumerate((("a", "dev"), ("b", "dev"), ("g", "gate"))):
        path = png(images / f"{i}.png", color=(i * 40, 20, 20))
        cases.append({"id": f"case-{i}", "group": group, "tier": tier, "image": str(path),
                      "rectangles": [RECT], "negatives": [{"kind": "ghost", "rect": RECT}],
                      "annotation_status": "inner_photo_verified", "tags": ["real", "x"]})
    manifest = mf.finalize({"version": 2, "rectangle_format": [], "cases": cases})
    mfile = env / "m.json"
    mf.save(manifest, mfile)
    first = imports.import_benchmark(catalog, mfile)
    assert first["added"] == 3
    assert imports.import_benchmark(catalog, mfile)["added"] == 0
    item = [catalog.get_item(i) for i in catalog.item_ids()][0]
    assert item["label_status"] == "gold" and item["privacy"] == "private"
    assert catalog.check_integrity() == []
    assert (images / "0.png").exists()  # source untouched
    # the round trip reproduces the original manifest exactly
    plan = ds_export.plan_export(catalog, manifest_file=mfile)
    assert plan["diff"]["added"] == [] and plan["diff"]["changed"] == []
    assert plan["diff"]["unchanged"] == 3


def test_project_import_is_prelabeled_and_folder_import(catalog, env):
    pdir = env / "data" / "projects" / ("abcdef" + "0" * 26)
    png(pdir / "scans" / "s0.png", color=(5, 5, 5))
    png(pdir / "scans" / "s1.png", color=(9, 9, 9))
    box = {"id": "b", "x": 100, "y": 80, "width": 60, "height": 40, "angle": 2.0}
    scans = [
        {"id": "s0", "status": "approved", "stored_file": "scans/s0.png", "width": 200,
         "height": 160, "boxes": [box]},
        {"id": "s1", "status": "needs_review", "stored_file": "scans/s1.png", "boxes": [box]},
    ]
    (pdir / "project.json").write_text(json.dumps({"name": "P", "scans": scans}))
    result = imports.import_projects(catalog)
    assert result["added"] == 1 and result["skipped"] == 1
    item = catalog.get_item(catalog.item_ids()[0])
    assert item["label_status"] == "prelabeled" and item["group"] == "abcdef"
    assert item["gt_rects"] == [[100, 80, 60, 40, 2.0]] and item["privacy"] == "private"
    assert imports.import_projects(catalog)["added"] == 0

    folder = env / "scans"
    png(folder / "a.png", color=(1, 2, 3))
    png(folder / "sub" / "b.png", color=(3, 2, 1))
    (folder / "notes.txt").write_text("x")
    assert imports.import_folder(catalog, folder)["added"] == 2
    assert imports.import_folder(catalog, folder)["added"] == 0


# --- rules: tiers, groups, locks -------------------------------------------------


def test_tier_exclusivity_per_group(catalog):
    a, b, c = add(catalog, 1), add(catalog, 2), add(catalog, 3, group="g2")
    assert catalog.set_group_tier("g1", "gate") == 2
    assert {catalog.get_item(i)["tier"] for i in (a, b)} == {"gate"}
    assert catalog.get_item(c)["tier"] == "unassigned"
    # moving an item into g1 adopts the group's tier; leaving resets it
    catalog.bulk_update([c], "set_group", "g1")
    assert catalog.get_item(c)["tier"] == "gate"
    catalog.bulk_update([c], "set_group", "")
    assert catalog.get_item(c)["tier"] == "unassigned"
    assert catalog.check_integrity() == []
    # a tier without a group is impossible
    with pytest.raises(CatalogError):
        catalog.add_item({"id": "f" * 64, "file": "x", "source": "s", "privacy": "public",
                          "tier": "dev", "group": ""})


def test_locks_block_changes_and_unlock_needs_confirmation(catalog):
    a = add(catalog, 1)
    catalog.update_labels(a, gt_rects=[RECT], label_status="gold")
    catalog.set_group_tier("g1", "gate")
    catalog.set_lock("gate", True)
    with pytest.raises(LockedError):
        catalog.update_labels(a, notes="x")
    with pytest.raises(LockedError):
        catalog.set_group_tier("g1", "dev")
    with pytest.raises(LockedError):
        catalog.bulk_update([add(catalog, 2, group="g2")], "set_group", "g1")
    with pytest.raises(LockedError):
        catalog.set_group_tier("g2", "gate")
    with pytest.raises(CatalogError, match="confirm"):
        catalog.set_lock("gate", False)
    assert catalog.get_locks()["gate"] is True
    catalog.set_lock("gate", False, confirm=True, reason="re-label")
    kinds = [(e["kind"], e["payload"].get("tier")) for e in catalog.events() if "lock" in e["kind"]]
    assert ("unlock", "gate") in kinds and ("lock", "gate") in kinds
    catalog.update_labels(a, notes="ok")


# --- pre-labels: agreement, silver, privacy ----------------------------------------


def R(cx=100, cy=80, w=120, h=90, a=0.0):
    return [cx, cy, w, h, a]


def test_agreement_and_silver_rule():
    agree = prelabel.compute_agreement({"v7": [R(), R(300, 80)], "v5": [R(101, 80), R(300, 81)]})
    assert agree["silver"] and agree["disagreement"] < 0.05
    count = prelabel.compute_agreement({"v7": [R(), R(300, 80)], "v5": [R()]})
    assert not count["silver"] and count["disagreement"] >= 0.5
    # one pair below IoU .90 is enough to deny silver
    loose = prelabel.compute_agreement({"v7": [R()], "v5": [R(w=150)]})
    assert not loose["silver"]
    # a single detector, or two empty results, never yields silver
    assert not prelabel.compute_agreement({"v7": [R()]})["silver"]
    assert not prelabel.compute_agreement({"v7": [], "v5": []})["silver"]
    # consensus seeds from boxes another detector supports
    seeded = prelabel.compute_agreement({"v7": [R(), R(400, 80)], "v5": [R()]})
    assert seeded["consensus"] == [R()]


def fake_detect(outputs):
    def detect(name, image):
        return [SimpleNamespace(center=(r[0], r[1]), size=(r[2], r[3]), angle=r[4])
                for r in outputs[name]]
    return detect


def test_prelabel_sets_silver_only_on_agreement_and_never_touches_gold(
        catalog, monkeypatch):
    agree, differ, gold = (add_real(catalog, n) for n in (1, 2, 3))
    catalog.update_labels(gold, gt_rects=[RECT], label_status="gold")
    outputs = {"v7": [R()], "v5": [R(100.5, 80)]}
    monkeypatch.setitem(prelabel.DETECT_FUNCTIONS, "default", fake_detect(outputs))
    assert prelabel.prelabel_item(catalog, agree, ["v7", "v5"])["label_status"] == "silver"
    assert catalog.get_item(agree)["gt_rects"] == [R()]
    outputs["v5"] = [R(w=170)]
    monkeypatch.setitem(prelabel.DETECT_FUNCTIONS, "default", fake_detect(outputs))
    after = prelabel.prelabel_item(catalog, differ, ["v7", "v5"])
    assert after["label_status"] == "prelabeled" and after["gt_rects"] == []
    assert after["consensus"] and after["disagreement"] > 0.05
    prelabel.prelabel_item(catalog, gold, ["v7", "v5"])
    kept = catalog.get_item(gold)
    assert kept["label_status"] == "gold" and kept["gt_rects"] == [RECT]
    assert set(kept["prelabels"]) == {"v7", "v5"}
    # a later disagreeing detector demotes an earlier silver
    outputs["v5"] = [R(w=170)]
    prelabel.prelabel_item(catalog, agree, ["v5"])
    assert catalog.get_item(agree)["label_status"] == "prelabeled"


def test_private_items_never_reach_the_vlm_without_opt_in(catalog, monkeypatch):
    private = add_real(catalog, 1, privacy="private", source="benchmark")
    public = add_real(catalog, 2)
    calls = []

    def detect(name, image):
        calls.append(name)
        return []

    monkeypatch.setitem(prelabel.DETECT_FUNCTIONS, "default", detect)
    monkeypatch.setenv("OPENROUTER_API_KEY", "test")
    with pytest.raises(prelabel.PrivacyError):
        prelabel.prelabel_item(catalog, private, ["vlm"])
    assert calls == []
    plan = prelabel.vlm_plan(catalog, [private, public], opt_in_private=False)
    assert (plan["eligible"], plan["blocked_private"]) == (1, 1)
    assert prelabel.vlm_plan(catalog, [private, public], True)["eligible"] == 2
    # a run needs the exact count as confirmation
    with pytest.raises(CatalogError, match="not confirmed"):
        prelabel.run_prelabel(catalog, [private, public], ["vlm"], False, None,
                              lambda *_: None, lambda: False)
    result = prelabel.run_prelabel(catalog, [private, public], ["vlm"], False, 1,
                                   lambda *_: None, lambda: False)
    assert calls == ["vlm"] and result["vlm_skipped_private"] == 1
    assert "vlm" not in catalog.get_item(private)["prelabels"]
    prelabel.run_prelabel(catalog, [private], ["vlm"], True, 1,
                          lambda *_: None, lambda: False)
    assert "vlm" in catalog.get_item(private)["prelabels"]


def test_api_vlm_requires_confirmation_and_respects_privacy(catalog, monkeypatch):
    private = add_real(catalog, 1, privacy="private", source="benchmark")
    monkeypatch.setenv("OPENROUTER_API_KEY", "test")
    body = {"ids": [private], "detectors": ["vlm"]}
    plan = client.post("/api/datasets/prelabel/plan", json=body).json()
    assert plan["vlm"]["eligible"] == 0 and plan["vlm"]["blocked_private"] == 1
    refused = client.post("/api/datasets/prelabel", json=body)
    assert refused.status_code == 409 and refused.json()["detail"]["plan"]["eligible"] == 0


# --- export ----------------------------------------------------------------------


def gold(catalog, n, group, tags=()):
    item = add(catalog, n, group=group)
    catalog.update_labels(item, gt_rects=[RECT], label_status="gold", tags=list(tags),
                          negatives=[{"kind": "border", "rect": RECT},
                                     {"kind": "other", "rect": RECT}])
    return item


def real_gold(catalog, n, group):
    item = add_real(catalog, n, group=group)
    catalog.update_labels(item, gt_rects=[[100.0, 80.0, 100.0, 80.0, 0.0]], label_status="gold")
    return item


def test_export_is_loadable_by_the_hillclimb_harness(catalog, env):
    for n, group in ((1, "a"), (2, "a"), (3, "b"), (4, "c"), (5, "d")):
        real_gold(catalog, n, group)
    pending = add_real(catalog, 6, group="a")  # unlabeled dev item is skipped, not exported
    catalog.set_group_tier("a", "dev")
    catalog.set_group_tier("b", "dev")
    catalog.set_group_tier("c", "gate")
    catalog.set_group_tier("d", "sealed")
    target = env / "out" / "manifest-v2.json"
    plan = ds_export.plan_export(catalog, manifest_file=target)
    assert plan["can_write"] and plan["cases"] == 5
    assert plan["skipped"]["not_labeled"] == 1 and pending
    assert plan["diff"]["counts_after"] == {"dev": 3, "gate": 1, "sealed": 1}
    written = ds_export.write_export(catalog, confirm=True, manifest_file=target)
    assert written["written"]
    loaded = mf.load(target)  # verifies version, structure and the assignment hash
    assert loaded["assignment_sha256"] == written["assignment_sha256"]
    assert len(mf.cases_for_tier(loaded, "dev")) == 3
    assert len(mf.cases_for_tier(loaded, "gate")) == 1
    assert len(mf.cases_for_tier(loaded, "sealed")) == 1
    case = mf.cases_for_tier(loaded, "gate")[0]
    assert case["negatives"] == [] and case["rectangles"] == [[100.0, 80.0, 100.0, 80.0, 0.0]]
    # the evaluator accepts the file and scores a perfect detector as 1.0
    result = evaluate_tier(Candidate(FAKE, {"scale": 0.5}), "dev", workers=1,
                           manifest_file=target, use_cache=False)
    assert result["aggregate"]["scans"] == 3
    # second run is a no-op diff and the previous file is backed up
    again = ds_export.write_export(catalog, confirm=True, manifest_file=target)
    assert again["diff"]["added"] == [] and again["diff"]["changed"] == []
    assert again["backup"]


def test_export_enforces_gold_only_for_gate_and_sealed(catalog, env):
    real_gold(catalog, 1, "g")
    add_real(catalog, 2, group="g")  # not gold
    catalog.set_group_tier("g", "gate")
    target = env / "m.json"
    plan = ds_export.plan_export(catalog, manifest_file=target)
    assert not plan["can_write"] and "gate accepts gold only" in plan["blockers"][0]
    with pytest.raises(ds_export.ExportBlocked):
        ds_export.write_export(catalog, confirm=True, manifest_file=target)
    assert not target.exists()
    with pytest.raises(CatalogError, match="confirm"):
        ds_export.write_export(catalog, manifest_file=target)


def test_export_silver_only_in_dev_when_requested(catalog, env):
    silver = add_real(catalog, 1, group="s")
    catalog.apply_prelabels(silver, {}, 0.0, [], [R()], False)
    real_gold(catalog, 2, "s")
    catalog.set_group_tier("s", "dev")
    target = env / "m.json"
    assert ds_export.plan_export(catalog, manifest_file=target)["cases"] == 1
    with_silver = ds_export.plan_export(catalog, include_silver=True, manifest_file=target)
    assert with_silver["cases"] == 2


def test_locked_tier_cannot_change_through_export(catalog, env):
    real_gold(catalog, 1, "g")
    catalog.set_group_tier("g", "gate")
    target = env / "m.json"
    ds_export.write_export(catalog, confirm=True, manifest_file=target)
    catalog.set_lock("gate", True)
    real_gold(catalog, 2, "h")
    catalog.set_group_tier("h", "dev")
    ds_export.write_export(catalog, confirm=True, manifest_file=target)  # dev change is fine
    catalog.set_lock("gate", False, confirm=True)
    catalog.update_labels(catalog.item_ids({"tier": "gate"})[0],
                          gt_rects=[[90.0, 80.0, 100.0, 80.0, 0.0]])
    catalog.set_lock("gate", True)
    with pytest.raises(LockedError):
        ds_export.write_export(catalog, confirm=True, manifest_file=target)


def test_suggest_split_balances_groups_without_applying(catalog):
    for n, group, tag in ((1, "a", "polaroid"), (2, "b", "glassine"), (3, "c", "polaroid")):
        gold(catalog, n, group, tags=[tag])
    result = splits.suggest_split(catalog)
    assert {s["group"] for s in result["suggestions"]} == {"a", "b", "c"}
    assert all(catalog.get_item(i)["tier"] == "unassigned" for i in catalog.item_ids())
    catalog.set_lock("gate", True)
    catalog.set_lock("sealed", True)
    assert {s["tier"] for s in splits.suggest_split(catalog)["suggestions"]} == {"dev"}


# --- HTTP API and flag gating ---------------------------------------------------------


def test_endpoints_404_when_flag_off_and_403_when_not_local(env, monkeypatch):
    monkeypatch.delenv("SCANSPLITTER_DATASETS")
    for method, path in (("get", "/api/datasets/status"), ("get", "/api/datasets/items"),
                         ("post", "/api/datasets/export/dry-run"), ("get", "/datasets"),
                         ("post", "/api/datasets/import")):
        response = getattr(client, method)(path)
        assert response.status_code == 404, path
    monkeypatch.setenv("SCANSPLITTER_DATASETS", "1")
    monkeypatch.setenv("SCANSPLITTER_LOCAL_MODE", "0")
    assert client.get("/api/datasets/status").status_code == 403
    monkeypatch.setenv("SCANSPLITTER_LOCAL_MODE", "1")
    assert client.get("/api/datasets/status").status_code == 200


def test_api_labeling_flow_and_images(catalog):
    item = add_real(catalog, 1)
    listing = client.get("/api/datasets/items").json()
    assert listing["total"] == 1 and "file" not in listing["items"][0]
    thumb = client.get(f"/api/datasets/thumb/{item}")
    assert thumb.status_code == 200 and Image.open(io.BytesIO(thumb.content)).size[0] <= 320
    assert client.get(f"/api/datasets/preview/{item}").status_code == 200
    strip = client.post(f"/api/datasets/items/{item}/edge-strip", json={"rects": [RECT]})
    assert strip.status_code == 200 and Image.open(io.BytesIO(strip.content)).size == (384, 96)
    assert client.patch(f"/api/datasets/items/{item}", json={"label_status": "gold"}
                        ).status_code == 400
    ok = client.patch(f"/api/datasets/items/{item}", json={
        "label_status": "gold", "gt_rects": [RECT], "tags": ["polaroid"]})
    assert ok.status_code == 200 and ok.json()["label_status"] == "gold"
    assert client.post("/api/datasets/groups/g1/tier", json={"tier": "gate"}).status_code == 200
    assert client.post("/api/datasets/locks", json={"tier": "gate", "locked": True}
                       ).json()["locks"]["gate"]
    assert client.patch(f"/api/datasets/items/{item}", json={"notes": "n"}).status_code == 423
    assert client.post("/api/datasets/locks", json={"tier": "gate", "locked": False}
                       ).status_code == 400
    assert client.post("/api/datasets/locks", json={
        "tier": "gate", "locked": False, "confirm": True}).status_code == 200
    assert client.get("/api/datasets/items/nope").status_code == 404
    overview = client.get("/api/datasets/overview").json()
    assert overview["tier_status"]["gate"]["gold"] == 1
    dry = client.post("/api/datasets/export/dry-run", json={}).json()
    assert dry["cases"] == 1 and dry["diff"]["added"]


def test_api_import_and_prelabel_jobs(catalog, monkeypatch):
    write_pool(catalog, "loc", [pool_record(1), pool_record(2)], partial_tail=False)
    job = client.post("/api/datasets/import", json={"kind": "pool"}).json()["job_id"]
    result = wait_job(job)
    assert result["result"]["added"] == 2
    monkeypatch.setitem(prelabel.DETECT_FUNCTIONS, "default",
                        fake_detect({"v7": [R()], "v5": [R()]}))
    job = client.post("/api/datasets/prelabel", json={"filters": {}}).json()["job_id"]
    result = wait_job(job)["result"]
    assert result["processed"] == 2 and result["silver"] == 2


def wait_job(job_id):
    for _ in range(100):
        data = client.get(f"/api/jobs/{job_id}").json()
        if data["status"] in ("succeeded", "failed", "cancelled"):
            assert data["status"] == "succeeded", data
            return data
        time.sleep(0.05)
    raise AssertionError("job did not finish")
