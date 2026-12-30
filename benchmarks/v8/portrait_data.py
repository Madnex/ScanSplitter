"""Source separation, training views and thresholds for labeled portrait crops."""

import cv2
import numpy as np


def validate(pages, existing):
    sources = {c["group"] for c in existing}
    ids = {c["id"] for c in existing}
    groups = {}
    for c in pages:
        group, split = c["group"], c["split"]
        if group in sources or c["id"] in ids:
            raise ValueError("Source already in a previous collection")
        if split not in ("train", "test") or groups.setdefault(group, split) != split:
            raise ValueError("Invalid source split")
        if not c["regions"] or any(type(a["photo"]) is not bool for a in c["regions"]):
            raise ValueError("Missing crop labels")
    if set(groups.values()) != {"train", "test"}:
        raise ValueError("Expected separate training and test sources")


def cutout(tile, rng):
    """Simulate low resolution and paper around an oval or hand-cut portrait."""
    size = len(tile)
    side = int(rng.integers(30, 85))
    small = cv2.resize(tile, (side, side), interpolation=cv2.INTER_AREA)
    gray = cv2.resize(cv2.cvtColor(small, cv2.COLOR_RGB2GRAY), (size, size)).astype(float)
    gray = (gray - gray.mean()) / max(gray.std(), 10) * rng.uniform(22, 55) + rng.uniform(100, 185)
    tint = rng.choice([[0, 0, 0], [12, 3, -12], [-45, 7, 43]])
    y, x = np.indices((size, size)) / (size - 1) * 2 - 1
    radius = np.hypot(x * rng.uniform(1, 1.45), y * rng.uniform(0.9, 1.2))
    edge = 1 + 0.09 * np.sin(5 * np.arctan2(y, x) + rng.uniform(0, 6))
    paper = rng.uniform(55, 235) + rng.normal(0, 4, (size, size, 1))
    return np.clip(
        np.where((radius < edge)[:, :, None], gray[:, :, None] + tint, paper), 0, 255
    ).astype("uint8")


def measure(scores, y):
    # Existing experimental thresholds for admitting extras and vetoing crops.
    return {
        key: dict(n=len(s), above_two=int((s > 2).sum()), below_zero=int((s < 0).sum()))
        for key, s in (("photos", scores[y == 1]), ("other", scores[y == 0]))
    }
