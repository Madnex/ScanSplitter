"""Export the catalog to the hill-climb harness manifest v2.

Reuses ``benchmarks.hillclimb.manifest`` (validation, assignment hash, atomic save and the
verifying loader); nothing about the format is duplicated here. Gate and sealed accept
gold only: any other item in those tiers blocks the export. Dev takes gold, and silver
only when ``include_silver`` is set (silver comes from the detectors themselves, so it is
off by default to keep detector-derived labels out of the optimizer's judge).
"""

from __future__ import annotations

import shutil
import sys
import tempfile
from pathlib import Path
from typing import Any

from .catalog import Catalog, CatalogError, LockedError, now_iso

REPO_ROOT = Path(__file__).resolve().parents[3]
EXPORT_NEGATIVE_KINDS = ("ghost", "border", "empty_sleeve")


class ExportUnavailable(CatalogError):
    """The benchmarks package is not importable (installed wheel without the repo)."""


class ExportBlocked(CatalogError):
    """The export would break a rule (gold-only tiers, locks, invalid groups)."""

    def __init__(self, message: str, blockers: list[str]) -> None:
        super().__init__(message)
        self.blockers = blockers


def _harness():
    try:
        from benchmarks.hillclimb import manifest as mf
        from benchmarks.hillclimb import paths
    except ImportError:
        if (REPO_ROOT / "benchmarks" / "hillclimb").is_dir() and str(REPO_ROOT) not in sys.path:
            sys.path.insert(0, str(REPO_ROOT))
            try:
                from benchmarks.hillclimb import manifest as mf
                from benchmarks.hillclimb import paths
            except ImportError as error:
                raise ExportUnavailable(str(error)) from error
        else:
            raise ExportUnavailable("benchmarks.hillclimb is not available") from None
    return mf, paths


def manifest_target() -> Path:
    return _harness()[1].manifest_path()


def build_manifest(catalog: Catalog, include_silver: bool = False) -> tuple[dict, dict]:
    """Return (unfinalized manifest, report with blockers/skips)."""
    mf, _ = _harness()
    blockers: list[str] = []
    skipped = {"unassigned": 0, "no_group": 0, "not_labeled": 0, "rejected": 0}
    dropped_negatives = 0
    cases = []
    for entry in catalog.item_ids(sort="id", limit=1_000_000):
        item = catalog.get_item(entry)
        tier, status = item["tier"], item["label_status"]
        if tier == "unassigned":
            skipped["unassigned"] += 1
            continue
        if not item["group"]:
            skipped["no_group"] += 1
            continue
        if status == "rejected":
            skipped["rejected"] += 1
            continue
        accepted = ("gold", "silver") if (tier == "dev" and include_silver) else ("gold",)
        if status not in accepted:
            if tier in ("gate", "sealed"):
                blockers.append(
                    f"{tier} accepts gold only: {item['id'][:12]} ({item['group']}) is {status}")
            else:
                skipped["not_labeled"] += 1
            continue
        negatives = [n for n in item["negatives"] if n["kind"] in EXPORT_NEGATIVE_KINDS]
        dropped_negatives += len(item["negatives"]) - len(negatives)
        case: dict[str, Any] = {
            "id": item["case_id"] or f"ds-{item['id'][:16]}",
            "group": item["group"], "tier": tier,
            "image": str(catalog.item_path(item).resolve()),
            "rectangles": item["gt_rects"], "negatives": negatives,
            "annotation_status": (
                "silver_auto" if status == "silver"
                else item["annotation_status"] or "inner_photo_verified"),
            "source_suite": item["source"],
        }
        if item["tags"]:
            case["tags"] = item["tags"]
        if item["width"] and item["height"]:
            case["image_size"] = [item["width"], item["height"]]
        cases.append(case)
    manifest = {
        "version": mf.VERSION,
        "rectangle_format": ["center_x", "center_y", "width", "height", "angle_degrees"],
        "target_definition": (
            "inner photographic image area; exclude white/cream print border, "
            "photo corners, tape, album page"
        ),
        "tier_note": "Exported from the dataset catalog (docs/specs/dataset-management.md).",
        "cases": cases,
    }
    ids = [c["id"] for c in cases]
    for dup in sorted({i for i in ids if ids.count(i) > 1}):
        blockers.append(f"duplicate case id {dup!r}")
    return manifest, {"blockers": blockers, "skipped": skipped,
                      "dropped_negatives": dropped_negatives}


def _brief(case: dict[str, Any]) -> dict[str, Any]:
    return {k: case.get(k) for k in ("group", "tier", "rectangles", "negatives",
                                     "annotation_status")}


def diff_manifests(current: dict | None, new: dict) -> dict[str, Any]:
    old_cases = {c["id"]: c for c in (current or {}).get("cases", [])}
    new_cases = {c["id"]: c for c in new["cases"]}
    changed = []
    for case_id in sorted(old_cases.keys() & new_cases.keys()):
        old, now = _brief(old_cases[case_id]), _brief(new_cases[case_id])
        fields = [k for k in old if old[k] != now[k]]
        if fields:
            changed.append({"id": case_id, "fields": fields, "tier": old["tier"],
                            "new_tier": now["tier"]})
    removed = sorted(old_cases.keys() - new_cases.keys())

    def tier_counts(cases):
        out = {"dev": 0, "gate": 0, "sealed": 0}
        for c in cases:
            out[c["tier"]] += 1
        return out

    return {
        "added": sorted(new_cases.keys() - old_cases.keys()),
        "removed": removed,
        "removed_tiers": {i: old_cases[i]["tier"] for i in removed},
        "changed": changed,
        "unchanged": len(old_cases.keys() & new_cases.keys()) - len(changed),
        "counts_before": tier_counts(old_cases.values()),
        "counts_after": tier_counts(new_cases.values()),
        "assignment_before": (current or {}).get("assignment_sha256"),
        "assignment_after": new.get("assignment_sha256"),
        "current_exists": current is not None,
    }


def _lock_blockers(catalog: Catalog, diff: dict[str, Any]) -> list[str]:
    """A locked gate/sealed tier must come out of an export byte-for-byte unchanged."""
    blockers = []
    for tier, locked in catalog.get_locks().items():
        if not locked:
            continue
        touched = (
            [i for i, t in diff["removed_tiers"].items() if t == tier]
            + [c["id"] for c in diff["changed"] if tier in (c["tier"], c["new_tier"])]
        )
        if touched:
            blockers.append(f"{tier} is locked but {len(touched)} of its cases would change")
        if diff["counts_after"][tier] > diff["counts_before"][tier]:
            blockers.append(f"{tier} is locked; new cases cannot be added to it")
    return blockers


def plan_export(catalog: Catalog, include_silver: bool = False,
                manifest_file: Path | None = None) -> dict[str, Any]:
    """Dry run: what would be written, the diff against the current manifest, blockers."""
    mf, _ = _harness()
    target = manifest_file or manifest_target()
    manifest, report = build_manifest(catalog, include_silver)
    blockers = list(report["blockers"])
    current = None
    if target.exists():
        try:
            current = mf.load(target)
        except mf.ManifestError as error:
            blockers.append(f"current manifest is invalid: {error}")
    try:
        mf.finalize(manifest)
    except mf.ManifestError as error:
        blockers.append(str(error))
    diff = diff_manifests(current, manifest)
    blockers += _lock_blockers(catalog, diff)
    return {
        "target": str(target), "include_silver": include_silver, "cases": len(manifest["cases"]),
        "diff": diff, "skipped": report["skipped"],
        "dropped_negatives": report["dropped_negatives"], "blockers": blockers,
        "can_write": not blockers and bool(manifest["cases"]),
    }


def write_export(catalog: Catalog, include_silver: bool = False, confirm: bool = False,
                 manifest_file: Path | None = None) -> dict[str, Any]:
    """Write the manifest (atomic) after a successful plan; backs up the previous file."""
    if not confirm:
        raise CatalogError("export needs confirm=true (run the dry run first)")
    mf, _ = _harness()
    plan = plan_export(catalog, include_silver, manifest_file)
    if not plan["can_write"]:
        if any("locked" in b for b in plan["blockers"]):
            raise LockedError("; ".join(plan["blockers"]))
        reasons = plan["blockers"] or ["nothing to export"]
        raise ExportBlocked("export blocked: " + "; ".join(reasons[:5]), reasons)
    target = Path(plan["target"])
    manifest, _ = build_manifest(catalog, include_silver)
    backup = None
    if target.exists():
        backup = target.with_name(f"{target.name}.bak-{now_iso().replace(':', '')}")
        shutil.copy2(target, backup)
    with tempfile.TemporaryDirectory() as tmp:  # verify with the real loader before replacing
        probe = Path(tmp) / "probe.json"
        mf.save(manifest, probe)
        mf.load(probe)
    mf.save(manifest, target)
    mf.load(target)
    catalog.log_event("export", None, {
        "target": str(target), "cases": len(manifest["cases"]), "include_silver": include_silver,
        "assignment_sha256": manifest["assignment_sha256"],
        "backup": str(backup) if backup else None})
    return {**plan, "written": True, "backup": str(backup) if backup else None,
            "assignment_sha256": manifest["assignment_sha256"]}
