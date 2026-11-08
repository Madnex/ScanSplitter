"""Add approved project scans to manifest v2 as cases.

How manifest-inner.json was derived (no script exists in the repo or its git
history): its rectangles were re-annotated by hand as *inner photographic image*
boxes, starting from the approved project boxes. Comparing both for the same
scans shows project boxes are looser (roughly 1 to 4 percent per side, they include
the white print border) while the stored annotation sits on the emulsion edge.
Exported project boxes are therefore tagged ``project_boxes_unverified`` and must be
reviewed before being trusted as inner-photo ground truth.
"""

from __future__ import annotations

import json
from pathlib import Path

from . import manifest as mf
from . import paths

APPROVED = ("approved", "auto_approved")
DEFAULT_STATUS = "project_boxes_unverified"


class ExportError(Exception):
    pass


def find_project(project: str, projects_root: Path | None = None) -> Path:
    root = projects_root or paths.projects_dir()
    matches = sorted(p for p in root.glob(f"{project}*") if (p / "project.json").is_file())
    if not matches:
        raise ExportError(f"no project matching {project!r} under {root}")
    if len(matches) > 1:
        raise ExportError(f"project prefix {project!r} is ambiguous: {[m.name for m in matches]}")
    return matches[0]


def export_project(
    project: str,
    group: str,
    tier: str,
    annotation_status: str = DEFAULT_STATUS,
    manifest_file: Path | None = None,
    projects_root: Path | None = None,
) -> dict[str, int]:
    """Add the approved scans of ``project`` as cases. Returns counts."""
    if tier not in mf.TIERS:
        raise ExportError(f"tier must be one of {mf.TIERS}")
    manifest_file = manifest_file or paths.manifest_path()
    manifest = mf.load(manifest_file) if manifest_file.exists() else {
        "version": mf.VERSION,
        "rectangle_format": ["center_x", "center_y", "width", "height", "angle_degrees"],
        "cases": [],
    }
    for case in manifest["cases"]:
        if case["group"] == group and case["tier"] != tier:
            raise ExportError(
                f"group {group!r} already lives in tier {case['tier']!r}; "
                "a group must never span two tiers"
            )
    project_dir = find_project(project, projects_root)
    data = json.loads((project_dir / "project.json").read_text())
    existing = {c["id"]: c for c in manifest["cases"]}
    added = skipped = 0
    for scan in data["scans"]:
        if scan.get("status") not in APPROVED or not scan.get("boxes"):
            continue
        case_id = f"real-{group}-{scan['id'][:8]}"
        if case_id in existing:
            skipped += 1
            continue
        image = (project_dir / scan["stored_file"]).resolve()
        if not image.is_file():
            raise ExportError(f"missing image {image}")
        manifest["cases"].append(
            {
                "id": case_id,
                "group": group,
                "tier": tier,
                "image": str(image),
                "rectangles": [
                    [b["x"], b["y"], b["width"], b["height"], b.get("angle", 0.0)]
                    for b in scan["boxes"]
                ],
                "negatives": [],
                "annotation_status": annotation_status,
                "project": project_dir.name,
                "image_size": [scan["width"], scan["height"]],
            }
        )
        added += 1
    mf.save(manifest, manifest_file)
    return {"added": added, "skipped": skipped, "total": len(manifest["cases"])}
