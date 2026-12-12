"""S1: Optuna study over the v7 constants.

Objective (maximise): group-CV dev mean BQ minus 0.5 * std across folds. Runtime p95 is a
constraint (<= 1.5x the default's p95 under the same parallel load). The study is stored in SQLite under the state dir, so it resumes.
With few dev groups the folds degrade to leave-one-group-out (with a warning). This
module is not protected: it only proposes candidates, never judges them.
"""

from __future__ import annotations

import time
import warnings
from pathlib import Path
from typing import Any

import numpy as np

from . import evaluator, paths, stats, v7_space
from . import manifest as mf
from .evaluator import Candidate

STUDY_NAME = "s1-v7"
RUNTIME_RATIO_LIMIT = 1.5  # ~ 2.5 s / 1.6 s solo p95 of the shipped default


def cv_objective(rows: list[dict[str, Any]], k: int = 5, seed: int = 0) -> dict[str, float]:
    groups = [r["group"] for r in rows]
    bq = np.array([r["box_quality"] for r in rows])
    folds = stats.group_kfold(groups, k=k, seed=seed)
    fold_means = np.array([bq[test].mean() for _, test in folds])
    std = float(fold_means.std())
    return {
        "score": float(fold_means.mean()) - 0.5 * std,
        "fold_mean": float(fold_means.mean()),
        "fold_std": std,
        "folds": len(folds),
    }


def run(
    n_trials: int = 10,
    time_budget_s: float | None = None,
    workers: int = 4,
    seed: int = 0,
    k: int = 5,
    manifest_file: Path | None = None,
) -> dict[str, Any]:
    import optuna

    optuna.logging.set_verbosity(optuna.logging.WARNING)
    manifest = mf.load(manifest_file)
    cases = mf.cases_for_tier(manifest, "dev")
    if not cases:
        raise mf.ManifestError("dev tier is empty")
    pred_dir, emb_dir = evaluator.cache_roots("dev")
    storage = f"sqlite:///{paths.state_dir() / 's1.db'}"

    def constraints(trial) -> list[float]:
        return trial.user_attrs.get("constraints", [1.0])

    sampler = optuna.samplers.TPESampler(seed=seed, constraints_func=constraints)
    study = optuna.create_study(
        study_name=STUDY_NAME, storage=storage, load_if_exists=True,
        direction="maximize", sampler=sampler,
    )
    if not study.trials:
        study.enqueue_trial(v7_space.defaults())  # trial 0 = shipped default

    def objective(trial) -> float:
        config = v7_space.suggest(trial)
        result = evaluator.evaluate_cases(
            Candidate("v7", config), cases, workers, pred_dir, emb_dir
        )
        cv = cv_objective(result["rows"], k=k, seed=seed)
        agg = result["aggregate"]
        # Parallel timings are inflated, so the constraint is relative to trial 0 (the
        # shipped default, same load): p95 may grow by at most RUNTIME_RATIO_LIMIT.
        # `accept` re-checks the absolute 2.5 s limit with serial timing.
        reference = (
            agg["runtime_p95"] if trial.number == 0
            else study.trials[0].user_attrs.get("runtime_p95", agg["runtime_p95"])
        )
        trial.set_user_attr(
            "constraints", [agg["runtime_p95"] - RUNTIME_RATIO_LIMIT * reference]
        )
        trial.set_user_attr("mean_bq", agg["mean_bq"])
        trial.set_user_attr("zero_edit_rate", agg["zero_edit_rate"])
        trial.set_user_attr("runtime_p95", agg["runtime_p95"])
        trial.set_user_attr("runtime_p50", agg["runtime_p50"])
        trial.set_user_attr("fold_std", cv["fold_std"])
        trial.set_user_attr("wall_seconds", result["wall_seconds"])
        return cv["score"]

    started = time.perf_counter()
    done_before = len(study.trials)
    with warnings.catch_warnings():
        warnings.simplefilter("once")
        study.optimize(
            objective, n_trials=n_trials, timeout=time_budget_s, catch=(Exception,)
        )
    elapsed = time.perf_counter() - started
    finished = [t for t in study.trials if t.state.name == "COMPLETE"]
    ran = len(study.trials) - done_before
    feasible = [t for t in finished if t.user_attrs.get("constraints", [1])[0] <= 0]
    best = max(feasible, key=lambda t: t.value, default=None)
    baseline = next((t for t in finished if t.number == 0), None)
    summary = {
        "trials_run": ran,
        "elapsed_seconds": elapsed,
        "trials_per_hour": ran / elapsed * 3600 if elapsed else 0.0,
        "storage": storage,
        "baseline": _brief(baseline),
        "best": _brief(best),
    }
    return summary


def _brief(trial) -> dict[str, Any] | None:
    if trial is None:
        return None
    return {
        "number": trial.number,
        "objective": trial.value,
        "mean_bq": trial.user_attrs.get("mean_bq"),
        "zero_edit_rate": trial.user_attrs.get("zero_edit_rate"),
        "runtime_p95": trial.user_attrs.get("runtime_p95"),
        "config": dict(trial.params),
    }
