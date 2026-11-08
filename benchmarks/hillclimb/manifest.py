"""Manifest v2: cases with album group, tier, negatives; hash-verified assignment.

PROTECTED (see integrity.py). The tier assignment is generated once and hashed
into the manifest; every loader recomputes and verifies that hash.
"""

from __future__ import annotations

import hashlib
import json
import os
import tempfile
from pathlib import Path
from typing import Any

from . import paths

TIERS = ("dev", "gate", "sealed")
NEGATIVE_KINDS = ("ghost", "border", "empty_sleeve")
VERSION = 2


class ManifestError(Exception):
    pass


def assignment_hash(cases: list[dict[str, Any]]) -> str:
    """sha256 of the sorted (case id, tier, group) assignment."""
    triples = sorted((c["id"], c["tier"], c["group"]) for c in cases)
    return hashlib.sha256(json.dumps(triples, separators=(",", ":")).encode()).hexdigest()


def validate(manifest: dict[str, Any]) -> None:
    """Structural checks: unique ids, valid tiers, one tier per group."""
    seen: set[str] = set()
    group_tier: dict[str, str] = {}
    for case in manifest["cases"]:
        for key in ("id", "group", "tier", "image", "rectangles"):
            if key not in case:
                raise ManifestError(f"case {case.get('id')!r} lacks {key!r}")
        if case["id"] in seen:
            raise ManifestError(f"duplicate case id {case['id']!r}")
        seen.add(case["id"])
        if case["tier"] not in TIERS:
            raise ManifestError(f"case {case['id']!r} has invalid tier {case['tier']!r}")
        for neg in case.get("negatives", []):
            if neg.get("kind") not in NEGATIVE_KINDS or len(neg.get("rect", [])) != 5:
                raise ManifestError(f"case {case['id']!r} has a malformed negative")
        previous = group_tier.setdefault(case["group"], case["tier"])
        if previous != case["tier"]:
            raise ManifestError(
                f"group {case['group']!r} is in two tiers ({previous}, {case['tier']})"
            )


def finalize(manifest: dict[str, Any]) -> dict[str, Any]:
    """Sort cases, validate, and (re)compute the assignment hash."""
    manifest["cases"] = sorted(manifest["cases"], key=lambda c: c["id"])
    validate(manifest)
    manifest["assignment_sha256"] = assignment_hash(manifest["cases"])
    return manifest


def save(manifest: dict[str, Any], path: Path | None = None) -> Path:
    path = path or paths.manifest_path()
    finalize(manifest)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent, suffix=".tmp")
    with os.fdopen(fd, "w") as handle:
        json.dump(manifest, handle, indent=1)
        handle.write("\n")
    os.replace(tmp, path)
    return path


def load(path: Path | None = None) -> dict[str, Any]:
    """Load and verify a manifest; raises ManifestError on any tampering."""
    path = path or paths.manifest_path()
    if not path.exists():
        raise ManifestError(f"{path} does not exist; run `build-manifest` first")
    manifest = json.loads(path.read_text())
    if manifest.get("version") != VERSION:
        raise ManifestError(f"{path} is not a manifest v{VERSION}")
    validate(manifest)
    expected = assignment_hash(manifest["cases"])
    if manifest.get("assignment_sha256") != expected:
        raise ManifestError(
            "tier/group assignment does not match the stored sha256; the manifest was "
            "edited by hand (use export-project / build-manifest to change it)"
        )
    return manifest


def cases_for_tier(manifest: dict[str, Any], tier: str) -> list[dict[str, Any]]:
    if tier not in TIERS:
        raise ManifestError(f"unknown tier {tier!r}; expected one of {TIERS}")
    return [c for c in manifest["cases"] if c["tier"] == tier]


def build_from_inner(inner: dict[str, Any]) -> dict[str, Any]:
    """Convert manifest-inner.json (all cases to ``dev``; group = album/project id)."""
    cases = []
    for old in inner["cases"]:
        case = {
            "id": old["id"],
            "group": old["project"],
            "tier": "dev",
            "image": old["image"],
            "rectangles": old["rectangles"],
            "negatives": [],
            "annotation_status": "inner_photo_verified",
            "source_suite": old["suite"],
        }
        for key in ("scenario", "tags", "image_size"):
            if key in old:
                case[key] = old[key]
        cases.append(case)
    manifest = {
        "version": VERSION,
        "rectangle_format": inner["rectangle_format"],
        "target_definition": (
            "inner photographic image area; exclude white/cream print border, "
            "photo corners, tape, album page"
        ),
        "tier_note": (
            "All cases start in dev: they come from only a few albums (see program spec)."
        ),
        "cases": cases,
    }
    return finalize(manifest)
