"""Hill-climb harness tests on small synthetic fixtures (no real scans, no models)."""

from __future__ import annotations

import dataclasses
import json
import warnings
from types import SimpleNamespace

import pytest
from PIL import Image

from benchmarks.hillclimb import export, gate, integrity, metrics, sealed, stats, v7_space
from benchmarks.hillclimb import manifest as mf
from benchmarks.hillclimb.evaluator import Candidate, evaluate_tier
from scansplitter.detector_v7 import V7Config

SIZE = (400, 300)
FAKE = f"{__name__}:fake_detector"


def fake_detector(image, scale=0.5):
    """Centered box covering ``scale`` of each side (ground truth uses scale 0.5)."""
    w, h = image.size
    return [SimpleNamespace(center=(w / 2, h / 2), size=(w * scale, h * scale), angle=0.0)]


GT = [[200.0, 150.0, 200.0, 150.0, 0.0]]


@pytest.fixture
def bench(tmp_path, monkeypatch):
    monkeypatch.setenv("SCANSPLITTER_REAL_BENCHMARK_DIR", str(tmp_path / "real"))
    images = tmp_path / "img"
    images.mkdir()
    cases = []
    for group, tier, count in (("a", "dev", 3), ("b", "dev", 3), ("c", "dev", 2),
                               ("g", "gate", 4), ("s", "sealed", 2)):
        for index in range(count):
            path = images / f"{group}{index}.png"
            Image.new("RGB", SIZE, (200 + index, 100, 50)).save(path)
            cases.append({"id": f"{group}{index}", "group": group, "tier": tier,
                          "image": str(path), "rectangles": GT})
    manifest = {"version": 2, "cases": cases}
    mf.save(manifest)
    return tmp_path


def test_manifest_hash_roundtrip_and_tamper(bench):
    manifest = mf.load()
    assert manifest["assignment_sha256"] == mf.assignment_hash(manifest["cases"])
    path = mf.paths.manifest_path()
    raw = json.loads(path.read_text())
    raw["cases"][0]["tier"] = "gate" if raw["cases"][0]["tier"] != "gate" else "dev"
    path.write_text(json.dumps(raw))
    with pytest.raises(mf.ManifestError):
        mf.load()


def test_hash_is_order_independent_and_sensitive():
    a = [{"id": "x", "tier": "dev", "group": "g"}, {"id": "y", "tier": "gate", "group": "h"}]
    assert mf.assignment_hash(a) == mf.assignment_hash(list(reversed(a)))
    b = [{**a[0], "group": "other"}, a[1]]
    assert mf.assignment_hash(a) != mf.assignment_hash(b)


def test_group_in_two_tiers_rejected():
    cases = [
        {"id": "1", "group": "g", "tier": "dev", "image": "x", "rectangles": []},
        {"id": "2", "group": "g", "tier": "gate", "image": "x", "rectangles": []},
    ]
    with pytest.raises(mf.ManifestError, match="two tiers"):
        mf.validate({"cases": cases})


def test_build_from_inner_puts_everything_in_dev():
    inner = {
        "rectangle_format": [],
        "cases": [{"id": "c1", "project": "p1", "suite": "real-dev", "image": "/x.jpg",
                   "rectangles": GT}],
    }
    built = mf.build_from_inner(inner)
    assert built["cases"][0]["tier"] == "dev" and built["cases"][0]["group"] == "p1"
    assert built["cases"][0]["annotation_status"] == "inner_photo_verified"


def _fake_project(root, project_id="abc123"):
    pdir = root / project_id
    (pdir / "scans").mkdir(parents=True)
    scans = []
    for index, status in enumerate(("approved", "auto_approved", "needs_review")):
        Image.new("RGB", (50, 40)).save(pdir / "scans" / f"s{index}.png")
        scans.append({
            "id": f"scan{index}0000", "status": status, "stored_file": f"scans/s{index}.png",
            "width": 50, "height": 40,
            "boxes": [{"id": "b", "x": 25, "y": 20, "width": 30, "height": 20, "angle": 1.5}],
        })
    (pdir / "project.json").write_text(json.dumps({"scans": scans}))
    return pdir


def test_export_project_defaults_and_group_exclusivity(bench, tmp_path):
    projects = tmp_path / "projects"
    _fake_project(projects)
    result = export.export_project("abc", "newalbum", "dev", projects_root=projects)
    assert result["added"] == 2  # only approved + auto_approved
    manifest = mf.load()
    added = [c for c in manifest["cases"] if c["group"] == "newalbum"]
    assert all(c["annotation_status"] == "project_boxes_unverified" for c in added)
    assert added[0]["rectangles"] == [[25, 20, 30, 20, 1.5]]
    again = export.export_project("abc", "newalbum", "dev", projects_root=projects)
    assert again["added"] == 0 and again["skipped"] == 2
    with pytest.raises(export.ExportError, match="two tiers|span"):
        export.export_project("abc", "newalbum", "gate", projects_root=projects)
    with pytest.raises(export.ExportError):
        export.export_project("abc", "x", "bogus", projects_root=projects)


def test_zero_edit_metric():
    perfect = metrics.score_scan(GT, GT)
    assert perfect["zero_edit"] and perfect["error_class"] == "ok"
    loose = metrics.score_scan(GT, [[200.0, 150.0, 215.0, 160.0, 0.0]])  # IoU ~ .87, count ok
    assert not loose["zero_edit"] and loose["count_correct"]
    assert loose["error_class"] == "loose"
    clipped = metrics.score_scan(GT, [[200.0, 150.0, 170.0, 130.0, 0.0]])
    assert clipped["error_class"] == "clipped"
    extra = metrics.score_scan(GT, GT + [[50.0, 50.0, 20.0, 20.0, 0.0]])
    assert not extra["zero_edit"] and extra["error_class"] == "extra"
    assert metrics.score_scan(GT, [])["error_class"] == "missed"
    assert metrics.score_scan([], [])["zero_edit"]


def test_bootstrap_detects_gain_and_is_deterministic():
    base = [0.5 + 0.01 * i for i in range(30)]
    better = [v + 0.05 for v in base]
    result = stats.paired_bootstrap(better, base, n_boot=2000)
    assert result["lower90"] > 0.04 and result["mean_diff"] == pytest.approx(0.05)
    assert stats.paired_bootstrap(better, base, n_boot=2000) == result
    noise = stats.paired_bootstrap([0.5, 0.6, 0.4, 0.5], [0.5, 0.5, 0.5, 0.5], n_boot=2000)
    assert noise["lower90"] < 0


def test_group_kfold_keeps_groups_together_and_falls_back():
    groups = ["a"] * 4 + ["b"] * 3 + ["c"] * 2 + ["d"] * 2 + ["e"] * 1 + ["f"] * 1
    folds = stats.group_kfold(groups, k=3)
    assert len(folds) == 3
    for train, test in folds:
        assert not set(train) & set(test)
        assert {groups[i] for i in train}.isdisjoint({groups[i] for i in test})
    assert sorted(i for _, test in folds for i in test) == list(range(len(groups)))
    with pytest.warns(UserWarning, match="leave-one-group-out"):
        loo = stats.group_kfold(["a", "a", "b", "c"], k=5)
    assert len(loo) == 3
    with warnings.catch_warnings():
        warnings.simplefilter("error")
        stats.group_kfold(groups, k=3)


def _rule(cand, inc, p95=1.0, drop=None):
    return stats.acceptance_rule(cand, inc, p95, synthetic_drop=drop, n_boot=2000)


def test_acceptance_rule_all_branches():
    inc = [0.70 + 0.005 * i for i in range(30)]
    good = [v + 0.04 for v in inc]
    assert _rule(good, inc)["accepted"]
    # one scan loses .2 while others gain: veto
    vetoed = list(good)
    vetoed[0] = inc[0] - 0.2
    result = _rule(vetoed, inc)
    assert not result["accepted"]
    assert any(c["name"] == "no_large_scan_regression" and c["passed"] is False
               for c in result["checks"])
    # many small losses: regression mass > 1/3 of gain
    mixed = [v + 0.1 if i < 5 else v - 0.06 for i, v in enumerate(inc)]
    assert not _rule(mixed, inc)["accepted"]
    # runtime and synthetic guard
    assert not _rule(good, inc, p95=2.6)["accepted"]
    assert _rule(good, inc, drop=0.02)["accepted"]
    assert not _rule(good, inc, drop=0.03)["accepted"]
    skipped = [c for c in _rule(good, inc)["checks"] if c["name"] == "synthetic_guard"][0]
    assert skipped["passed"] is None
    assert not _rule(inc, inc)["accepted"]  # no gain


def test_evaluator_dev_tier_and_error_classes(bench):
    good = evaluate_tier(Candidate(FAKE, {"scale": 0.5}), "dev", workers=1)
    assert good["aggregate"]["scans"] == 8 and good["aggregate"]["zero_edit_rate"] == 1.0
    assert good["aggregate"]["mean_bq"] == pytest.approx(1.0)
    bad = evaluate_tier(Candidate(FAKE, {"scale": 0.7}), "dev", workers=1)
    assert bad["aggregate"]["mean_bq"] < 0.9 and bad["aggregate"]["zero_edit_rate"] == 0.0
    again = evaluate_tier(Candidate(FAKE, {"scale": 0.7}), "dev", workers=1)
    assert again["cache_hits"] == 8  # prediction cache


def test_evaluate_empty_tier_fails_clearly(bench):
    manifest = mf.load()
    manifest["cases"] = [c for c in manifest["cases"] if c["tier"] != "gate"]
    mf.save(manifest)
    with pytest.raises(mf.ManifestError, match="empty"):
        evaluate_tier(Candidate(FAKE, {}), "gate", workers=1)
    with pytest.raises(gate.GateError, match="empty"):
        gate.query(Candidate(FAKE, {}), baseline=True, workers=1)


def test_ladder_step_values():
    assert gate.ladder_step(40) == pytest.approx(0.1 / 40 ** (1 / 3))
    assert gate.ladder_step(1000) == pytest.approx(0.01)
    assert gate.decide(0.80, 0.70, 0.05) and not gate.decide(0.72, 0.70, 0.05)
    assert not gate.decide(0.9, None, 0.05)


def test_gate_ladder_budget_and_privacy(bench):
    good = Candidate(FAKE, {"scale": 0.5})
    worse = Candidate(FAKE, {"scale": 0.6})
    with pytest.raises(gate.GateError, match="baseline"):
        gate.query(good, workers=1)
    first = gate.query(worse, baseline=True, workers=1, set_budget=4)
    assert set(first) == {"decision", "score"} and first["decision"] == "accept"
    better = gate.query(good, workers=1)
    assert better["decision"] == "accept" and better["score"] == 1.0
    stalled = gate.query(good, workers=1)  # same score: needs best + step
    assert stalled["decision"] == "reject"
    state = gate.load_state()
    assert state["queries"] == 3 and state["best_score"] == 1.0
    gate.query(good, workers=1)
    with pytest.raises(gate.GateError, match="budget exhausted"):
        gate.query(good, workers=1)
    assert gate.load_state()["queries"] == 4  # the refused query is not counted
    assert not (gate.paths.state_dir() / "cache").exists()  # no gate predictions persisted


def test_sealed_requires_confirmation_and_logs(bench):
    cand = Candidate(FAKE, {"scale": 0.5})
    with pytest.raises(sealed.SealedError, match="confirm-human-milestone"):
        sealed.run(cand, confirm_human_milestone=False, workers=1)
    entry = sealed.run(cand, confirm_human_milestone=True, workers=1, note="t")
    assert entry["aggregate"]["scans"] == 2
    lines = (sealed.paths.state_dir() / "sealed_log.jsonl").read_text().splitlines()
    assert len(lines) == 1 and json.loads(lines[0])["note"] == "t"


def test_protected_files_unchanged():
    assert integrity.mismatches() == [], "protected harness files changed; see `verify`"


def test_integrity_detects_tampering(tmp_path, monkeypatch):
    recorded = integrity.compute()
    fake = tmp_path / "hashes.json"
    first = next(iter(recorded))
    fake.write_text(json.dumps({**recorded, first: "0" * 64}))
    monkeypatch.setattr(integrity, "HASH_FILE", fake)
    assert integrity.mismatches() == [first]
    with pytest.raises(integrity.IntegrityError):
        integrity.require_intact()


def test_v7_space_matches_config_defaults():
    defaults = {f.name: f.default for f in dataclasses.fields(V7Config)}
    assert set(v7_space.SPACE) == set(defaults)
    for name, param in v7_space.SPACE.items():
        assert param["default"] == defaults[name], name
        assert param["low"] < param["high"] and param["low"] <= param["default"] <= param["high"]
    with pytest.raises(TypeError):
        V7Config(not_a_parameter=1)
