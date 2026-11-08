"""Sealed-tier evaluation: human-run milestone only.

PROTECTED (see integrity.py).
"""

from __future__ import annotations

import json
import subprocess
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from . import evaluator, paths
from . import manifest as mf
from .evaluator import Candidate


class SealedError(Exception):
    pass


def git_sha() -> str | None:
    try:
        out = subprocess.run(
            ["git", "rev-parse", "HEAD"], cwd=paths.REPO_ROOT, capture_output=True, text=True,
            check=True,
        )
        return out.stdout.strip()
    except (OSError, subprocess.CalledProcessError):
        return None


def run(
    candidate: Candidate,
    confirm_human_milestone: bool,
    note: str = "",
    workers: int = 4,
    manifest_file: Path | None = None,
) -> dict[str, Any]:
    if not confirm_human_milestone:
        raise SealedError(
            "sealed evaluation is a human milestone action: "
            "pass --confirm-human-milestone (agents must never run this)"
        )
    manifest = mf.load(manifest_file)
    if not mf.cases_for_tier(manifest, "sealed"):
        raise SealedError("sealed tier is empty: nothing to evaluate")
    result = evaluator.evaluate_tier(
        candidate, "sealed", workers=workers, manifest_file=manifest_file, use_cache=False
    )
    result["rows"] = evaluator.strip_private(result["rows"])
    entry = {
        "time": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "git_sha": git_sha(),
        "note": note,
        **result,
    }
    with open(paths.state_dir() / "sealed_log.jsonl", "a") as handle:
        handle.write(json.dumps(entry) + "\n")
    return entry
