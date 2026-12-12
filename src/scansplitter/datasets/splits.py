"""Suggested tier split: assign unassigned groups so tags and sizes balance across tiers.

Only suggests; nothing is applied. Groups already in a tier stay put, locked tiers are
never filled, and only groups with at least one gold item are considered (an unlabeled
group would put unreviewed scans into a tier).
"""

from __future__ import annotations

from typing import Any

from .catalog import COVERAGE_TAGS, TARGETS, Catalog


def suggest_split(catalog: Catalog) -> dict[str, Any]:
    locks = catalog.get_locks()
    groups = [g for g in catalog.groups() if g["tier"] in ("unassigned", "dev", "gate", "sealed")]
    state = {tier: {"scans": 0, "groups": 0, "tags": {}} for tier in TARGETS}
    pending = []
    for g in groups:
        if g["tier"] in state:
            state[g["tier"]]["scans"] += g["gold"]
            state[g["tier"]]["groups"] += 1 if g["gold"] else 0
            for tag, n in g["tags"].items():
                state[g["tier"]]["tags"][tag] = state[g["tier"]]["tags"].get(tag, 0) + n
        elif g["tier"] == "unassigned" and g["gold"] > 0:
            pending.append(g)
    # Gate/sealed first (scarcer), biggest groups first for a stable greedy fill.
    pending.sort(key=lambda g: (-g["gold"], g["group"]))
    open_tiers = [t for t in ("gate", "sealed", "dev") if not locks.get(t, False)]
    suggestions = []
    for g in pending:
        best, best_score = None, None
        for tier in open_tiers:
            scans_target, groups_target = TARGETS[tier]
            current = state[tier]
            deficit = max(0.0, 1 - current["scans"] / scans_target) \
                + 0.5 * max(0.0, 1 - current["groups"] / groups_target)
            new_tags = sum(1 for tag in g["tags"]
                           if tag in COVERAGE_TAGS and current["tags"].get(tag, 0) == 0)
            overshoot = 1.0 if current["scans"] >= scans_target and \
                current["groups"] >= groups_target else 0.0
            score = deficit + 0.15 * new_tags - overshoot
            if best_score is None or score > best_score:
                best, best_score = tier, score
        if best is None:
            continue
        state[best]["scans"] += g["gold"]
        state[best]["groups"] += 1
        for tag, n in g["tags"].items():
            state[best]["tags"][tag] = state[best]["tags"].get(tag, 0) + n
        suggestions.append({"group": g["group"], "tier": best, "gold": g["gold"],
                            "tags": sorted(g["tags"])})
    projected = {t: {"scans": v["scans"], "groups": v["groups"],
                     "missing_tags": [tag for tag in COVERAGE_TAGS if v["tags"].get(tag, 0) == 0]}
                 for t, v in state.items()}
    return {"suggestions": suggestions, "projected": projected,
            "note": "Heuristic: fills each tier toward its target, preferring groups that add "
                    "uncovered tags. Review before applying."}
