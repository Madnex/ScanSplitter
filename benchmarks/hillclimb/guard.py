"""Optional synthetic regression guard (never an acceptance criterion by itself).

PROTECTED (see integrity.py). Uses the existing synthetic suites through the
``benchmarks/evaluate.py`` machinery (suite name -> manifest case list, micro box quality).
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from . import evaluator, paths
from .evaluator import Candidate

BENCH = paths.REPO_ROOT / "benchmarks"
DEFAULT_MANIFESTS = (BENCH / "manifest.json", BENCH / "robustness" / "manifest.json")
DEFAULT_SUITES = ("scansplitter", "robust-dev", "robust-holdout")


def suite_cases(manifests: tuple[Path, ...], suites: tuple[str, ...]) -> dict[str, list[dict]]:
    out: dict[str, list[dict]] = {}
    for manifest_path in manifests:
        data = json.loads(Path(manifest_path).read_text())
        for case in data["cases"]:
            if case["suite"] in suites:
                out.setdefault(case["suite"], []).append(
                    {
                        "id": case["id"],
                        "group": case["suite"],
                        "image": str((Path(manifest_path).parent / case["image"]).resolve()),
                        "rectangles": case["rectangles"],
                    }
                )
    return out


def synthetic_drop(
    candidate: Candidate,
    incumbent: Candidate,
    manifests: tuple[Path, ...] = DEFAULT_MANIFESTS,
    suites: tuple[str, ...] = DEFAULT_SUITES,
    workers: int = 4,
) -> dict[str, Any]:
    """Per-suite micro box quality of both candidates; ``drop`` = worst (inc - cand)."""
    pred_dir = paths.state_dir() / "cache" / "predictions"
    emb_dir = paths.state_dir() / "cache" / "embeddings"
    per_suite = {}
    for suite, cases in suite_cases(manifests, suites).items():
        cand = evaluator.evaluate_cases(candidate, cases, workers, pred_dir, emb_dir)
        inc = evaluator.evaluate_cases(incumbent, cases, workers, pred_dir, emb_dir)
        per_suite[suite] = {
            "candidate": cand["aggregate"]["box_quality_micro"],
            "incumbent": inc["aggregate"]["box_quality_micro"],
        }
    if not per_suite:
        raise ValueError(f"no synthetic cases found for suites {suites}")
    drop = max(v["incumbent"] - v["candidate"] for v in per_suite.values())
    return {"drop": drop, "suites": per_suite}
