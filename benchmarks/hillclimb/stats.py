"""Paired bootstrap, group k-fold, and the section-4 acceptance rule.

PROTECTED (see integrity.py).
"""

from __future__ import annotations

import warnings
from dataclasses import dataclass
from typing import Any

import numpy as np

MAX_SCAN_LOSS = 0.15
REGRESSION_MASS_FRACTION = 1 / 3
MAX_RUNTIME_P95 = 2.5
MAX_SYNTHETIC_DROP = 0.02  # 2 points of box quality (fractions, not percent)
MAX_MODEL_BYTES = 50 * 1024 * 1024
LOWER_BOUND_LEVEL = 0.90


def paired_bootstrap(
    candidate: list[float] | np.ndarray,
    incumbent: list[float] | np.ndarray,
    n_boot: int = 10_000,
    seed: int = 0,
) -> dict[str, float]:
    """Scan-level paired bootstrap of mean(candidate - incumbent).

    ``lower90`` is the one-sided 90% lower bound (10th percentile of the bootstrap
    distribution); ``ci95`` is the two-sided 95% interval.
    """
    diff = np.asarray(candidate, float) - np.asarray(incumbent, float)
    if diff.size == 0:
        raise ValueError("no scans to compare")
    rng = np.random.default_rng(seed)
    idx = rng.integers(0, diff.size, size=(n_boot, diff.size))
    means = diff[idx].mean(axis=1)
    return {
        "mean_diff": float(diff.mean()),
        "lower90": float(np.percentile(means, 100 * (1 - LOWER_BOUND_LEVEL))),
        "ci95_low": float(np.percentile(means, 2.5)),
        "ci95_high": float(np.percentile(means, 97.5)),
        "n": int(diff.size),
    }


def group_kfold(
    groups: list[str], k: int = 5, seed: int = 0
) -> list[tuple[list[int], list[int]]]:
    """Group k-fold: (train_idx, test_idx) with every group wholly in one test fold.

    With fewer than ``k`` distinct groups this falls back to leave-one-group-out and
    emits a warning. Groups are dealt largest-first into the currently smallest fold.
    """
    unique = sorted(set(groups))
    if len(unique) < 2:
        raise ValueError("need at least two groups for group cross-validation")
    if len(unique) < k:
        warnings.warn(
            f"only {len(unique)} groups for k={k}: falling back to leave-one-group-out",
            stacklevel=2,
        )
        k = len(unique)
    rng = np.random.default_rng(seed)
    order = list(rng.permutation(len(unique)))
    sizes = {g: groups.count(g) for g in unique}
    ranked = sorted((unique[i] for i in order), key=lambda g: -sizes[g])
    folds: list[list[str]] = [[] for _ in range(k)]
    load = [0] * k
    for g in ranked:
        j = int(np.argmin(load))
        folds[j].append(g)
        load[j] += sizes[g]
    out = []
    for fold_groups in folds:
        test = [i for i, g in enumerate(groups) if g in fold_groups]
        train = [i for i, g in enumerate(groups) if g not in fold_groups]
        out.append((train, test))
    return out


@dataclass
class Check:
    name: str
    passed: bool | None  # None = skipped
    detail: str


def acceptance_rule(
    candidate_bq: list[float],
    incumbent_bq: list[float],
    candidate_runtime_p95: float,
    synthetic_drop: float | None = None,
    model_bytes: int | None = None,
    n_boot: int = 10_000,
    seed: int = 0,
) -> dict[str, Any]:
    """Program spec section 4, rules 1 to 4 (the gate query, rule 5, is in gate.py).

    1. paired bootstrap 90% lower bound of mean(BQ_C - BQ_I) > 0
    2. no scan loses more than .15, and the total loss on regressing scans is at most
       1/3 of the total gain
    3. runtime p95 <= 2.5 s (and model files <= 50 MB when ``model_bytes`` is given)
    4. synthetic guard drop <= 2 points (skipped when ``synthetic_drop`` is None)
    """
    cand, inc = np.asarray(candidate_bq, float), np.asarray(incumbent_bq, float)
    if cand.shape != inc.shape:
        raise ValueError("candidate and incumbent must score the same scans")
    boot = paired_bootstrap(cand, inc, n_boot=n_boot, seed=seed)
    diff = cand - inc
    gain = float(diff[diff > 0].sum())
    loss = float(-diff[diff < 0].sum())
    worst = float(-diff.min()) if diff.size else 0.0
    checks = [
        Check("bootstrap_lower90_positive", boot["lower90"] > 0,
              f"lower90={boot['lower90']:+.4f} mean_diff={boot['mean_diff']:+.4f}"),
        Check("no_large_scan_regression", worst <= MAX_SCAN_LOSS + 1e-12,
              f"worst scan loss={max(worst, 0.0):.4f} (limit {MAX_SCAN_LOSS})"),
        Check("regression_mass", loss <= REGRESSION_MASS_FRACTION * gain + 1e-12,
              f"loss={loss:.4f} gain={gain:.4f} (loss must be <= gain/3)"),
        Check("runtime_p95", candidate_runtime_p95 <= MAX_RUNTIME_P95,
              f"p95={candidate_runtime_p95:.3f}s (limit {MAX_RUNTIME_P95}s)"),
        Check("model_size", None if model_bytes is None else model_bytes <= MAX_MODEL_BYTES,
              "skipped" if model_bytes is None else f"{model_bytes} bytes"),
        Check("synthetic_guard", None if synthetic_drop is None
              else synthetic_drop <= MAX_SYNTHETIC_DROP + 1e-12,
              "skipped" if synthetic_drop is None
              else f"drop={synthetic_drop:+.4f} (limit {MAX_SYNTHETIC_DROP})"),
    ]
    return {
        "accepted": all(c.passed is not False for c in checks),
        "bootstrap": boot,
        "gain": gain,
        "loss": loss,
        "checks": [c.__dict__ for c in checks],
    }
