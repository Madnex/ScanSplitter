"""Model presets and per-preset cost estimates for the grid+zoom detector.

The client only ever sends a preset id; the model strings come from this allowlist (plus the
server's own env-configured models as the ``custom`` preset). Price estimates multiply typical
per-call token counts by the OpenRouter price of each call's model. Prices come from the public
``GET /api/v1/models`` listing (no key needed), fetched lazily and cached in-process; a static
table is the fallback when the fetch fails.
"""

from __future__ import annotations

import json
import os
import threading
import time
import urllib.request
from dataclasses import dataclass
from typing import Any

MODELS_ENDPOINT = "https://openrouter.ai/api/v1/models"
PRICING_TTL_SECONDS = 24 * 3600
PRICING_RETRY_SECONDS = 600  # after a failed fetch, use the static table for this long
PRICING_TIMEOUT_SECONDS = 4.0
DEFAULT_PRESET_ID = "opus"
CUSTOM_PRESET_ID = "custom"

OPUS = "anthropic/claude-opus-5.5"
SONNET = "anthropic/claude-sonnet-5.5"
HAIKU = "anthropic/claude-haiku-5.5"

# Typical tokens per page for the two call kinds, calibrated so Opus 5.5 comes out at about
# the measured $0.09 per page. The refine calls carry most of the image tokens (one zoomed
# crop per print, up to six per request, plus a re-check round for prints that moved).
TYPICAL_TOKENS = {
    "overview": {"prompt": 5000, "completion": 800},
    "refine": {"prompt": 11000, "completion": 500},
}

# USD per token (prompt, completion), used when the live listing cannot be fetched.
FALLBACK_PRICES: dict[str, tuple[float, float]] = {
    OPUS: (4e-6, 2e-5),
    SONNET: (2e-6, 1e-5),
    HAIKU: (1e-7, 5e-7),
}


class GridZoomPresetError(ValueError):
    """The requested preset id is not in the allowlist."""


@dataclass(frozen=True)
class Preset:
    id: str
    label: str
    overview: str
    refine: str


PRESETS: tuple[Preset, ...] = (
    Preset("opus", "Opus 5.5 (most accurate)", OPUS, OPUS),
    Preset("sonnet", "Sonnet 5.5 (untested)", SONNET, SONNET),
    Preset("haiku", "Haiku 5.5 (cheapest, looser edges)", HAIKU, HAIKU),
    Preset("haiku-opus", "Haiku finds, Opus refines", HAIKU, OPUS),
)


# --- configuration ----------------------------------------------------------------


def env_models() -> tuple[str, str] | None:
    """(overview, refine) from the server env, or None when neither variable is set."""
    overview = os.environ.get("SCANSPLITTER_GRIDZOOM_MODEL", "").strip()
    refine = os.environ.get("SCANSPLITTER_GRIDZOOM_REFINE_MODEL", "").strip()
    if not overview and not refine:
        return None
    overview = overview or OPUS
    return overview, refine or overview


def _env_matching_preset() -> Preset | None:
    models = env_models()
    if models is None:
        return None
    return next((p for p in PRESETS if (p.overview, p.refine) == models), None)


def list_presets() -> list[Preset]:
    """The allowlist: the fixed presets plus a ``custom`` entry for unmatched env models."""
    presets = list(PRESETS)
    models = env_models()
    if models is not None and _env_matching_preset() is None:
        presets.append(Preset(CUSTOM_PRESET_ID, "Server default", *models))
    return presets


def default_preset_id() -> str:
    """The env-configured models when set (a matching preset or ``custom``), else opus."""
    if env_models() is None:
        return DEFAULT_PRESET_ID
    matching = _env_matching_preset()
    return matching.id if matching else CUSTOM_PRESET_ID


def resolve_preset(preset_id: str | None) -> Preset:
    """Look a preset id up in the allowlist; None means the server default. Unknown raises."""
    wanted = preset_id if preset_id else default_preset_id()
    for preset in list_presets():
        if preset.id == wanted:
            return preset
    raise GridZoomPresetError(
        f"unknown grid+zoom preset {wanted!r}; expected one of: "
        + ", ".join(p.id for p in list_presets()))


# --- pricing ----------------------------------------------------------------------

_pricing_lock = threading.Lock()
_pricing_cache: dict[str, Any] = {"prices": None, "expires": 0.0, "live": False}


def _fetch_models() -> dict[str, tuple[float, float]]:
    """Per-token (prompt, completion) USD prices from OpenRouter's public model listing."""
    request = urllib.request.Request(MODELS_ENDPOINT, headers={
        "Accept": "application/json", "User-Agent": "ScanSplitter pricing"})
    with urllib.request.urlopen(request, timeout=PRICING_TIMEOUT_SECONDS) as response:  # noqa: S310
        body = json.loads(response.read())
    prices: dict[str, tuple[float, float]] = {}
    for entry in body.get("data", []):
        pricing = entry.get("pricing") or {}
        try:
            prices[str(entry["id"])] = (float(pricing["prompt"]), float(pricing["completion"]))
        except (KeyError, TypeError, ValueError):
            continue
    return prices


def model_prices() -> dict[str, tuple[float, float]]:
    """Live prices (cached 24 h); on any failure the static table, retried after 10 minutes."""
    now = time.monotonic()
    with _pricing_lock:
        if _pricing_cache["prices"] is not None and now < _pricing_cache["expires"]:
            return _pricing_cache["prices"]
        try:
            prices = {**FALLBACK_PRICES, **_fetch_models()}
            _pricing_cache.update(prices=prices, expires=now + PRICING_TTL_SECONDS, live=True)
        except Exception:  # network, JSON, anything: the estimate must never break a page
            _pricing_cache.update(prices=dict(FALLBACK_PRICES),
                                  expires=now + PRICING_RETRY_SECONDS, live=False)
        return _pricing_cache["prices"]


def pricing_is_live() -> bool:
    return bool(_pricing_cache["live"])


def reset_pricing_cache() -> None:
    with _pricing_lock:
        _pricing_cache.update(prices=None, expires=0.0, live=False)


def _call_cost(model: str, kind: str, prices: dict[str, tuple[float, float]]) -> float:
    prompt_price, completion_price = prices.get(model) or FALLBACK_PRICES.get(model, (0.0, 0.0))
    tokens = TYPICAL_TOKENS[kind]
    return tokens["prompt"] * prompt_price + tokens["completion"] * completion_price


def estimate_cost_usd(preset: Preset) -> float:
    """Typical tokens per page times the models' per-token prices (overview + refine calls)."""
    prices = model_prices()
    return round(_call_cost(preset.overview, "overview", prices)
                 + _call_cost(preset.refine, "refine", prices), 4)


def cost_override() -> float | None:
    """SCANSPLITTER_GRIDZOOM_COST_PER_IMAGE when set to a valid number."""
    raw = os.environ.get("SCANSPLITTER_GRIDZOOM_COST_PER_IMAGE", "").strip()
    try:
        return float(raw) if raw else None
    except ValueError:
        return None


def preset_cost_usd(preset: Preset) -> float:
    """Per-page estimate; the explicit env override applies to the default preset only."""
    override = cost_override()
    if override is not None and preset.id == default_preset_id():
        return override
    return estimate_cost_usd(preset)


def describe_presets() -> list[dict[str, Any]]:
    return [{"id": p.id, "label": p.label,
             "models": {"overview": p.overview, "refine": p.refine},
             "estimated_cost_per_page_usd": preset_cost_usd(p)}
            for p in list_presets()]
