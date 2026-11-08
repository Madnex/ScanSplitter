"""Locations of the private real benchmark and the hill-climb state (outside the repo)."""

from __future__ import annotations

import os
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]


def real_dir() -> Path:
    override = os.environ.get("SCANSPLITTER_REAL_BENCHMARK_DIR")
    return Path(override) if override else Path.home() / ".scansplitter" / "real-benchmark"


def state_dir() -> Path:
    path = real_dir() / "hillclimb"
    path.mkdir(parents=True, exist_ok=True)
    return path


def manifest_path() -> Path:
    return real_dir() / "manifest-v2.json"


def inner_manifest_path() -> Path:
    return real_dir() / "manifest-inner.json"


def projects_dir() -> Path:
    override = os.environ.get("SCANSPLITTER_DATA_DIR")
    root = Path(override) if override else Path.home() / ".scansplitter"
    return root / "projects"
