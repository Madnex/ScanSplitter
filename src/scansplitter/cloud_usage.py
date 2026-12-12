"""Model and cost transparency for the OpenRouter-backed detectors.

``describe()`` says which models a detector will use and what a page is expected to cost;
``clear()`` / ``collect()`` bracket one detection call and return what it actually used
(same shape for ``openrouter`` and ``gridzoom``):

    {detector, models, requests, cached_requests, tokens: {prompt, completion},
     cost_usd (None = not reported), cached}
"""

from __future__ import annotations

from typing import Any

from . import gridzoom, gridzoom_presets, llm_detector

CLOUD_DETECTORS = ("openrouter", "gridzoom")


def describe() -> dict[str, dict[str, Any]]:
    """Configured models and per-page estimate for each cloud detector."""
    return {
        "openrouter": {"models": {"detect": llm_detector.openrouter_model()},
                       "estimated_cost_per_page_usd": llm_detector.vlm_cost_per_image()},
        "gridzoom": {"models": {"overview": gridzoom.gridzoom_model(),
                                "refine": gridzoom.gridzoom_refine_model()},
                     "estimated_cost_per_page_usd": gridzoom.gridzoom_cost_per_image(),
                     "default_preset": gridzoom_presets.default_preset_id(),
                     "presets": gridzoom_presets.describe_presets()},
    }


def clear() -> None:
    """Drop stale per-thread results before a detection call."""
    llm_detector.pop_last_usage()
    gridzoom.pop_last_result()


def collect(mode: str) -> dict[str, Any] | None:
    """Usage of this thread's last detection when ``mode`` is a cloud detector."""
    if mode == "openrouter":
        return llm_detector.pop_last_usage()
    if mode == "gridzoom":
        run = gridzoom.pop_last_result()
        return run.summary() if run is not None else None
    return None


def add_totals(total: dict[str, Any], info: dict[str, Any]) -> dict[str, Any]:
    """Fold one run into a running total; cost stays None once any run reported none."""
    cost = info.get("cost_usd")
    known = total.get("cost_known", True) and cost is not None
    return {
        "pages": total.get("pages", 0) + 1,
        "requests": total.get("requests", 0) + int(info.get("requests", 0)),
        "cached_pages": total.get("cached_pages", 0) + (1 if info.get("cached") else 0),
        "cost_usd": round(total.get("cost_usd", 0.0) + (cost or 0.0), 6),
        "cost_known": known,
    }
