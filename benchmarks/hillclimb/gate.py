"""Ladder gate with a persistent, enforced query budget.

PROTECTED (see integrity.py). The CLI output is ONLY accept/reject and the gate score
rounded to 0.01; per-scan gate data is never printed, logged or cached. State holds
rounded scores only.
"""

from __future__ import annotations

import json
import os
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from . import evaluator, paths
from . import manifest as mf
from .evaluator import Candidate

DEFAULT_BUDGET = 100


class GateError(Exception):
    pass


def ladder_step(n_gate: int) -> float:
    """max(0.01, 0.1 / n_gate^(1/3)) (Blum & Hardt ladder step)."""
    if n_gate <= 0:
        raise GateError("gate tier is empty")
    return max(0.01, 0.1 / n_gate ** (1 / 3))


def state_path() -> Path:
    return paths.state_dir() / "gate_state.json"


def load_state() -> dict[str, Any]:
    path = state_path()
    if path.exists():
        return json.loads(path.read_text())
    return {"budget": DEFAULT_BUDGET, "queries": 0, "best_score": None, "log": []}


def save_state(state: dict[str, Any]) -> None:
    path = state_path()
    fd, tmp = tempfile.mkstemp(dir=path.parent, suffix=".tmp")
    with os.fdopen(fd, "w") as handle:
        json.dump(state, handle, indent=1)
    os.chmod(tmp, 0o600)
    os.replace(tmp, path)


def decide(rounded_score: float, best_score: float | None, step: float) -> bool:
    """Accept iff the score reaches best + step (ties on the float edge count as reached)."""
    return best_score is not None and rounded_score + 1e-9 >= best_score + step


def query(
    candidate: Candidate,
    baseline: bool = False,
    workers: int = 4,
    manifest_file: Path | None = None,
    set_budget: int | None = None,
) -> dict[str, Any]:
    """Spend one gate query. Returns {"decision", "score"} and nothing else.

    ``baseline=True`` records the incumbent's score as the first rung (also a query).
    """
    manifest = mf.load(manifest_file)
    cases = mf.cases_for_tier(manifest, "gate")
    if not cases:
        raise GateError(
            "gate tier is empty: add albums that are not in dev with "
            "`export-project --tier gate` before using the gate"
        )
    state = load_state()
    if set_budget is not None:
        state["budget"] = int(set_budget)
    if state["queries"] >= state["budget"]:
        raise GateError(
            f"gate query budget exhausted ({state['queries']}/{state['budget']}); "
            "collect a new gate set instead of reusing this one"
        )
    if state["best_score"] is None and not baseline:
        raise GateError("no gate baseline yet: run `gate --baseline` for the incumbent first")
    # Count the query before evaluating so a crash cannot be used to probe for free.
    state["queries"] += 1
    save_state(state)
    result = evaluator.evaluate_tier(
        candidate, "gate", workers=workers, manifest_file=manifest_file, use_cache=False
    )
    score = round(result["aggregate"]["mean_bq"], 2)
    step = ladder_step(len(cases))
    if baseline:
        accepted = True
    else:
        accepted = decide(score, state["best_score"], step)
    if accepted:
        state["best_score"] = score
    state["log"].append(
        {"time": datetime.now(timezone.utc).isoformat(timespec="seconds"),
         "score": score, "accepted": accepted, "baseline": baseline}
    )
    save_state(state)
    return {"decision": "accept" if accepted else "reject", "score": score}
