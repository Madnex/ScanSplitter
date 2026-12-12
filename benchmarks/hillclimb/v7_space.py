"""Machine-readable S1 search space over ``V7Config`` (program spec section 6, stage S1).

Each entry: type ('float' | 'int'), low, high, optional log scale, and the shipped default
(which must equal ``V7Config`` - checked by a test). Ranges are deliberately moderate
(roughly 0.5x to 2x of the default, wider where a threshold is poorly anchored) so TPE
spends its budget near sensible values.
"""

from __future__ import annotations

from typing import Any

Param = dict[str, Any]


def _f(low: float, high: float, default: float, log: bool = False) -> Param:
    return {"type": "float", "low": low, "high": high, "default": default, "log": log}


def _i(low: int, high: int, default: int) -> Param:
    return {"type": "int", "low": low, "high": high, "default": default, "log": False}


SPACE: dict[str, Param] = {
    # inner-edge tightening
    "side_min_step": _f(4.0, 14.0, 7.0),
    "side_max_depth_ratio": _f(0.05, 0.18, 0.10),
    "side_min_band_ratio": _f(0.006, 0.030, 0.012, log=True),
    "side_flat_factor": _f(1.0, 2.6, 1.6),
    "side_vote_fraction": _f(0.35, 0.80, 0.55),
    "side_inlier_fraction": _f(0.55, 0.92, 0.75),
    "side_line_tol_min": _f(0.8, 3.0, 1.5),
    "side_line_tol_ratio": _f(0.002, 0.010, 0.004, log=True),
    "tighten_min_move": _f(0.8, 3.0, 1.5),
    "tighten_passes": _i(1, 3, 2),
    # v3 proposals
    "v3_color_cap": _f(18.0, 48.0, 30.0),
    "v3_delta_floor": _f(10.0, 28.0, 18.0),
    "v3_delta_floor_capped": _f(6.0, 20.0, 12.0),
    "v3_density": _f(0.08, 0.30, 0.16),
    "v3_min_fill": _f(0.20, 0.50, 0.32),
    "v3_max_aspect": _f(3.5, 7.0, 5.0),
    "v3_dedup_iou": _f(0.40, 0.75, 0.55),
    # chroma proposals
    "chroma_min_lum": _f(60.0, 130.0, 90.0),
    "chroma_page_b": _f(130.0, 148.0, 138.0),
    "chroma_delta": _f(5.0, 16.0, 9.0),
    "chroma_min_solidity": _f(0.60, 0.90, 0.75),
    "chroma_max_aspect": _f(2.5, 6.0, 4.0),
    # scoring and arbitration
    "score_cap": _f(18.0, 50.0, 30.0),
    "score_percentile": _f(10.0, 60.0, 30.0),
    "select_margin": _f(0.0, 8.0, 3.0),
    "select_standalone": _f(12.0, 36.0, 22.0),
    "select_contained": _f(0.40, 0.85, 0.6),
    "select_anchor_overlap": _f(0.30, 0.75, 0.5),
    # ghost rejection
    "ghost_low_std": _f(14.0, 32.0, 22.0),
    "ghost_low_fine": _f(2.5, 7.0, 4.6),
    "ghost_alt_fine": _f(1.5, 4.0, 2.6),
    "ghost_alt_std": _f(20.0, 42.0, 30.0),
    "ghost_min_step": _f(3.0, 12.0, 6.0),
    "ghost_quantile": _f(50.0, 95.0, 75.0),
    "ghost_factor": _f(0.5, 1.1, 0.8),
    # v5 stage knobs
    "v5_prompt_margin": _f(0.02, 0.15, 0.08),
    "v5_frame_max_area": _f(0.08, 0.30, 0.18),
}


def defaults() -> dict[str, Any]:
    return {name: p["default"] for name, p in SPACE.items()}


def suggest(trial) -> dict[str, Any]:
    """Draw a config from an Optuna trial."""
    config: dict[str, Any] = {}
    for name, p in SPACE.items():
        if p["type"] == "int":
            config[name] = trial.suggest_int(name, p["low"], p["high"])
        else:
            config[name] = trial.suggest_float(name, p["low"], p["high"], log=p["log"])
    return config
