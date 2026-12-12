"""Pre-label jobs: v7/v5/VLM proposals, disagreement score, consensus seed, silver rule.

Silver is set automatically only when at least two detectors ran, they found the same
number (>= 1) of photos, and every matched pair of boxes has IoU >= 0.90 for every pair of
detectors. Gold always needs a human. Private items never reach the VLM (an external
API) unless the run explicitly opts in; a VLM run also needs a count confirmation.
"""

from __future__ import annotations

import time
from collections.abc import Callable
from datetime import datetime, timezone
from itertools import combinations
from typing import Any

from PIL import Image

from .. import cloud_usage, gridzoom, gridzoom_presets
from ..benchmark_metrics import best_pairs
from ..llm_detector import (
    is_openrouter_configured,
    openrouter_model,
    pop_last_usage,
    vlm_cost_per_image,
)
from .catalog import Catalog, CatalogError

SILVER_IOU = 0.90
SEED_IOU = 0.50
AGREEMENT_DETECTORS = ("v7", "v5", "vlm")  # "project" boxes are not a detector
DETECTOR_MODES = {"v7": "scansplitterv7", "v5": "scansplitterv5", "vlm": "openrouter",
                  "gridzoom": "gridzoom"}
# Detectors that send the image to an external API: they need the privacy opt-in, a count
# confirmation, and are not part of the silver agreement (gridzoom is its own layer).
EXTERNAL_DETECTORS = ("vlm", "gridzoom")
Progress = Callable[[int, str], None]


class PrivacyError(CatalogError):
    """A private item would be sent to an external API without an explicit opt-in."""


def _rr(rect: list[float]):
    return ((rect[0], rect[1]), (rect[2], rect[3]), rect[4])


def _pair_stats(a: list[list[float]], b: list[list[float]]) -> tuple[float, list[float]]:
    """(pair disagreement in [0,1], IoUs of the matched pairs)."""
    count_term = abs(len(a) - len(b)) / max(len(a), len(b), 1)
    pairs = best_pairs([_rr(r) for r in a], [_rr(r) for r in b])
    ious = [p[2] for p in pairs]
    if ious:
        mean_iou = sum(ious) / len(ious)
    else:
        mean_iou = 1.0 if not a and not b else 0.0
    return min(1.0, count_term + (1.0 - mean_iou)), ious


def compute_agreement(rects_by_detector: dict[str, list[list[float]]]) -> dict[str, Any]:
    """Disagreement score, consensus seed and the silver decision for one item."""
    names = [n for n in AGREEMENT_DETECTORS if n in rects_by_detector]
    primary = names[0] if names else None
    if len(names) < 2:
        seed = rects_by_detector[primary] if primary else []
        return {"disagreement": None, "consensus": seed, "silver": False}
    scores, all_ious = [], []
    for first, second in combinations(names, 2):
        score, ious = _pair_stats(rects_by_detector[first], rects_by_detector[second])
        scores.append(score)
        all_ious.append((rects_by_detector[first], rects_by_detector[second], ious))
    counts = {len(rects_by_detector[n]) for n in names}
    silver = (
        len(counts) == 1 and counts.pop() >= 1
        and all(i and min(i) >= SILVER_IOU for _, _, i in all_ious)
    )
    # Consensus seed: the primary detector's boxes that at least one other detector
    # supports (IoU >= 0.5); the whole primary set when nothing is supported.
    base = rects_by_detector[primary]
    supported = set()
    for other in names[1:]:
        for i, _j, iou in best_pairs([_rr(r) for r in base],
                                     [_rr(r) for r in rects_by_detector[other]]):
            if iou >= SEED_IOU:
                supported.add(i)
    seed = [base[i] for i in sorted(supported)] or list(base)
    return {"disagreement": round(sum(scores) / len(scores), 4), "consensus": seed,
            "silver": silver}


# --- detector execution ---------------------------------------------------------


def _default_detect(name: str, image: Image.Image,
                    gridzoom_preset: str | None = None) -> list[Any]:
    from ..detection import detect_regions

    return detect_regions(image, DETECTOR_MODES[name], 0.02, 0.8,
                          gridzoom_preset=gridzoom_preset)


# Replaceable in tests so no models or network are touched. Called as ``(name, image)``,
# plus a third ``gridzoom_preset`` argument only for a gridzoom run with an explicit preset.
DETECT_FUNCTIONS: dict[str, Callable[..., list[Any]]] = {"default": _default_detect}


def check_preset(gridzoom_preset: str | None) -> str | None:
    """Allowlist check; an unknown id is a CatalogError (400 at the API)."""
    if gridzoom_preset is None:
        return None
    try:
        if not gridzoom_preset:
            raise gridzoom_presets.GridZoomPresetError("gridzoom_preset must be a preset id")
        gridzoom_presets.resolve_preset(gridzoom_preset)
    except gridzoom_presets.GridZoomPresetError as exc:
        raise CatalogError(str(exc)) from exc
    return gridzoom_preset


def region_to_rect(region: Any) -> list[float]:
    return [round(float(region.center[0]), 2), round(float(region.center[1]), 2),
            round(float(region.size[0]), 2), round(float(region.size[1]), 2),
            round(float(region.angle), 2)]


def _external_cost(name: str, gridzoom_preset: str | None = None) -> float:
    if name == "gridzoom":
        return gridzoom.gridzoom_cost_per_image(gridzoom_preset)
    return vlm_cost_per_image()


def _external_model(name: str, gridzoom_preset: str | None = None) -> str:
    if name != "gridzoom":
        return openrouter_model()
    preset = gridzoom_presets.resolve_preset(gridzoom_preset)
    overview, refine = preset.overview, preset.refine
    return overview if overview == refine else f"{overview}+{refine}"


def vlm_plan(catalog: Catalog, ids: list[str], opt_in_private: bool,
             detectors: tuple[str, ...] = ("vlm",),
             gridzoom_preset: str | None = None) -> dict[str, Any]:
    """Count and cost preview shown to the user before any external (paid) run.

    ``eligible`` counts (item, detector) runs, which is the number to confirm; a gridzoom
    run is about two requests per page and is priced by its own estimate.
    """
    gridzoom_preset = check_preset(gridzoom_preset)
    names = [d for d in EXTERNAL_DETECTORS if d in detectors] or ["vlm"]
    eligible = {n: 0 for n in names}
    blocked = 0
    for item_id in ids:
        item = catalog.get_item(item_id)
        if item["privacy"] == "private" and not opt_in_private:
            blocked += 1
            continue
        for name in names:
            if name not in item["prelabels"]:
                eligible[name] += 1
    total = sum(eligible.values())
    cost = sum(eligible[n] * _external_cost(n, gridzoom_preset) for n in names)
    return {
        "model": " / ".join(_external_model(n, gridzoom_preset) for n in names),
        "configured": is_openrouter_configured(),
        "eligible": total, "blocked_private": blocked,
        "cost_per_image_usd": round(cost / total, 4) if total else _external_cost(names[0], gridzoom_preset),
        "estimated_cost_usd": round(cost, 4),
        "opt_in_private": opt_in_private, "detectors": names,
        "note": "Estimate only; images already in the OpenRouter cache cost nothing."
                + (" Gridzoom makes about 2 requests per page and takes tens of seconds."
                   if "gridzoom" in names else ""),
    }


def prelabel_item(
    catalog: Catalog, item_id: str, detectors: list[str], opt_in_private: bool = False,
    gridzoom_preset: str | None = None,
) -> dict[str, Any]:
    """Run detectors on one item and persist the proposals and derived fields."""
    unknown = [d for d in detectors if d not in DETECTOR_MODES]
    if unknown:
        raise CatalogError(f"unknown detectors {unknown}; expected {sorted(DETECTOR_MODES)}")
    gridzoom_preset = check_preset(gridzoom_preset)
    item = catalog.get_item(item_id)
    if any(d in EXTERNAL_DETECTORS for d in detectors) and item["privacy"] == "private" \
            and not opt_in_private:
        raise PrivacyError(
            f"item {item_id[:8]} is private; VLM pre-labeling needs the per-run private opt-in"
        )
    Image.MAX_IMAGE_PIXELS = 300_000_000
    detect = DETECT_FUNCTIONS["default"]
    with Image.open(catalog.item_path(item)) as handle:
        image = handle.convert("RGB")
    fresh: dict[str, Any] = {}
    for name in detectors:
        start = time.perf_counter()
        cloud_usage.clear()
        if name == "gridzoom" and gridzoom_preset:
            regions = detect(name, image, gridzoom_preset)
        else:
            regions = detect(name, image)
        fresh[name] = {
            "rects": [region_to_rect(r) for r in regions],
            "runtime": round(time.perf_counter() - start, 3),
            "model": _external_model(name, gridzoom_preset) if name in EXTERNAL_DETECTORS else DETECTOR_MODES[name],
            "ts": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        }
        if name == "gridzoom":
            run = gridzoom.pop_last_result()
            if run is not None:
                fresh[name]["note"] = run.page_note
                fresh[name]["usage"] = run.summary()
        elif name == "vlm":
            usage = pop_last_usage()
            if usage is not None:
                fresh[name]["usage"] = {**usage, "detector": "vlm"}
    merged = {**item["prelabels"], **fresh}
    if not any(n in merged for n in AGREEMENT_DETECTORS):
        # e.g. a gridzoom-only run: nothing to compare, keep what the item already has.
        return catalog.apply_prelabels(
            item_id, fresh, item["disagreement"], item["consensus"], None, clear_silver=False)
    agreement = compute_agreement({
        n: merged[n]["rects"] for n in AGREEMENT_DETECTORS if n in merged})
    silver_rects = None
    if agreement["silver"]:
        silver_rects = merged[[n for n in AGREEMENT_DETECTORS if n in merged][0]]["rects"]
    return catalog.apply_prelabels(
        item_id, fresh, agreement["disagreement"], agreement["consensus"], silver_rects,
        clear_silver=not agreement["silver"],
    )


def run_prelabel(
    catalog: Catalog, ids: list[str], detectors: list[str], opt_in_private: bool,
    confirm_vlm_count: int | None, progress: Progress, cancelled: Callable[[], bool],
    gridzoom_preset: str | None = None,
) -> dict[str, Any]:
    """Job worker body. Validates the VLM confirmation before touching anything."""
    external = [d for d in EXTERNAL_DETECTORS if d in detectors]
    use_vlm = bool(external)
    if use_vlm:
        plan = vlm_plan(catalog, ids, opt_in_private, tuple(external), gridzoom_preset)
        if not plan["configured"]:
            raise CatalogError("OPENROUTER_API_KEY is not configured")
        if confirm_vlm_count != plan["eligible"]:
            raise CatalogError(
                f"VLM run not confirmed: {plan['eligible']} images "
                f"(~${plan['estimated_cost_usd']}) need confirm_vlm_count={plan['eligible']}"
            )
    done, failed, skipped_private, silver = 0, [], 0, 0
    actual: dict[str, Any] = {}
    for index, item_id in enumerate(ids):
        if cancelled():
            break
        progress(int(100 * index / max(1, len(ids))), f"{index + 1}/{len(ids)}")
        names = list(detectors)
        item = catalog.get_item(item_id)
        if use_vlm and item["privacy"] == "private" and not opt_in_private:
            names = [n for n in names if n not in EXTERNAL_DETECTORS]
            skipped_private += 1
        # Already paid for; the plan did not count those either.
        names = [n for n in names if n not in EXTERNAL_DETECTORS or n not in item["prelabels"]]
        if not names:
            continue
        try:
            updated = prelabel_item(catalog, item_id, names, opt_in_private, gridzoom_preset)
            done += 1
            silver += updated["label_status"] == "silver"
            for name in names:
                usage = (updated.get("prelabels", {}).get(name) or {}).get("usage")
                if name in EXTERNAL_DETECTORS and isinstance(usage, dict):
                    actual = cloud_usage.add_totals(actual, usage)
        except Exception as error:  # one broken scan must not abort the batch
            failed.append({"id": item_id, "error": str(error)[:300]})
    result = {"processed": done, "failed": failed, "vlm_skipped_private": skipped_private,
              "silver": silver, "total": len(ids)}
    if use_vlm:
        result["cost"] = {
            "estimated_usd": plan["estimated_cost_usd"], "model": plan["model"],
            "actual_usd": actual.get("cost_usd", 0.0),
            "reported": actual.get("cost_known", True), "requests": actual.get("requests", 0),
            "cached_pages": actual.get("cached_pages", 0), "pages": actual.get("pages", 0)}
    return result
