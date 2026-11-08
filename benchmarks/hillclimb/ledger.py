"""Append-only ledger of evaluated and accepted candidates."""

from __future__ import annotations

import json
import subprocess
from datetime import datetime, timezone
from typing import Any

from . import paths
from .sealed import git_sha


def ledger_path():
    return paths.state_dir() / "ledger.jsonl"


def rows() -> list[dict[str, Any]]:
    path = ledger_path()
    if not path.exists():
        return []
    return [json.loads(line) for line in path.read_text().splitlines() if line.strip()]


def next_number() -> int:
    numbers = [r["number"] for r in rows() if r.get("number") is not None]
    return max(numbers, default=0) + 1


def append(
    candidate: dict[str, Any],
    dev: dict[str, Any],
    decision: str,
    rationale: str = "",
    gate: dict[str, Any] | None = None,
    comparison: dict[str, Any] | None = None,
    accepted_number: int | None = None,
) -> dict[str, Any]:
    row = {
        "time": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "number": accepted_number,  # set only for accepted candidates (hc/NNNN)
        "git_sha": git_sha(),
        "candidate": candidate,
        "dev": dev,
        "comparison": comparison,
        "decision": decision,
        "gate": gate,
        "rationale": rationale,
    }
    with open(ledger_path(), "a") as handle:
        handle.write(json.dumps(row) + "\n")
    return row


def tag_accepted(number: int) -> str:
    """Create git tag ``hc/NNNN`` on HEAD."""
    tag = f"hc/{number:04d}"
    subprocess.run(["git", "tag", tag], cwd=paths.REPO_ROOT, check=True)
    return tag
