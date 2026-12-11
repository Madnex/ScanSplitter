"""Classical edge snapping: nudge each side of a rotated box onto the nearest strong edge.

Post-step for model or detector boxes. For every side a band perpendicular to the
side is searched for a straight edge that is consistent along the side. The side
moves only when that edge is strong in absolute terms, clearly stronger than the
edge (if any) at the current position and clearly stronger than competing edges
in the band. Otherwise the side stays. Boxes stay rotated rectangles.

Deterministic and local: all work happens on a downscaled grayscale copy.
"""

from __future__ import annotations

from dataclasses import dataclass

import cv2
import numpy as np

Rect = tuple[float, float, float, float, float]  # cx, cy, w, h, angle (degrees)
SIDES = ("l", "r", "t", "b")


@dataclass(frozen=True)
class SnapConfig:
    work_max: int = 1600  # long side of the working image
    search_frac: float = 0.08  # half-width of the band, fraction of sqrt(w*h)
    min_search_px: float = 3.0  # at working resolution
    max_search_px: float = 40.0
    chunks: int = 8  # segments along a side that each get a profile
    span: float = 0.8  # middle share of the side that is used
    percentile: float = 35.0  # consistency: share of chunks (1 - p/100) that must agree
    grad_halfwidth: int = 2  # px, box difference either side of a position
    min_strength: float = 15.0  # gray levels of step needed at the new position
    rel_strength: float = 0.5  # candidate must reach this share of the band's strongest edge
    cur_ratio: float = 0.0  # candidate must beat the edge at the current position by this
    allow_outward: bool = False  # also consider edges outside the current side
    min_move_px: float = 1.0  # smaller moves are ignored
    max_shrink: float = 0.5  # result may not be smaller than this share of the input


def _gray_work(image_bgr: np.ndarray, work_max: int) -> tuple[np.ndarray, float]:
    h, w = image_bgr.shape[:2]
    scale = min(1.0, work_max / max(h, w))
    img = image_bgr
    if scale < 1.0:
        img = cv2.resize(image_bgr, (max(1, round(w * scale)), max(1, round(h * scale))),
                         interpolation=cv2.INTER_AREA)
    gray = img if img.ndim == 2 else cv2.cvtColor(img, cv2.COLOR_BGR2GRAY)
    return gray.astype(np.float32), scale


def _axes(angle: float) -> tuple[np.ndarray, np.ndarray]:
    t = np.deg2rad(angle)
    return np.array([np.cos(t), np.sin(t)]), np.array([-np.sin(t), np.cos(t)])


def _patch(gray: np.ndarray, cx: float, cy: float, w: float, h: float, angle: float,
           margin: int) -> np.ndarray:
    """Rect content, axis aligned, with ``margin`` px of context on every side."""
    wi, hi = int(round(w)) + 2 * margin, int(round(h)) + 2 * margin
    ux, uy = _axes(angle)
    ox = cx - ux[0] * wi / 2 - uy[0] * hi / 2
    oy = cy - ux[1] * wi / 2 - uy[1] * hi / 2
    m = np.array([[ux[0], uy[0], ox], [ux[1], uy[1], oy]], dtype=np.float32)
    return cv2.warpAffine(gray, m, (wi, hi), flags=cv2.INTER_LINEAR | cv2.WARP_INVERSE_MAP,
                          borderMode=cv2.BORDER_REPLICATE)


def _edge_profile(strip: np.ndarray, cfg: SnapConfig) -> np.ndarray:
    """Consistent edge strength per column of ``strip`` (rows run along the side).

    Rows are averaged in chunks, the signed step is measured per chunk, and the
    result at each column is a low percentile over chunks, so one chunk of
    handwriting or content cannot create an edge. Only edges of the same sign
    count together.
    """
    rows, width = strip.shape
    lo, hi = int(rows * (1 - cfg.span) / 2), int(rows * (1 + cfg.span) / 2)
    k = max(2, min(cfg.chunks, (hi - lo) // 4))
    edges = np.linspace(lo, hi, k + 1).astype(int)
    prof = np.stack([strip[a:b].mean(axis=0) for a, b in zip(edges[:-1], edges[1:])])
    g = cfg.grad_halfwidth
    csum = np.concatenate([np.zeros((k, 1), np.float32), np.cumsum(prof, axis=1)], axis=1)
    grad = np.zeros_like(prof)
    xs = np.arange(g, width - g)
    after = (csum[:, xs + g + 1] - csum[:, xs + 1]) / g
    before = (csum[:, xs] - csum[:, xs - g]) / g
    grad[:, xs] = after - before
    # tolerate 1 px jitter between chunks
    kern = np.ones((1, 3), np.uint8)
    pos = cv2.dilate(grad, kern)
    neg = -cv2.erode(grad, kern)
    e_pos = np.percentile(pos, cfg.percentile, axis=0)
    e_neg = np.percentile(neg, cfg.percentile, axis=0)
    return np.maximum(np.maximum(e_pos, e_neg), 0.0)


def _decide(profile: np.ndarray, centre: int, band: int, cfg: SnapConfig
            ) -> tuple[float, dict[str, float]]:
    """Return (offset, stats); offset is in profile columns from ``centre`` (0 = keep).

    Candidates are local peaks of the edge profile in the allowed direction (inward
    only by default, since the target is the inner image). The nearest candidate that
    is strong in absolute terms and relative to the strongest edge in the band wins,
    provided it also beats the edge already at the current position by ``cur_ratio``.
    """
    window = profile[centre - band: centre + band + 1]
    local = float(profile[max(0, centre - 1): centre + 2].max())
    top = float(window.max())
    stats = {"raw": 0.0, "strength": 0.0, "local": local, "top": top}
    best = None
    for x in range(1, len(window) - 1):
        value = float(window[x])
        offset = x - band
        if not (value >= window[x - 1] and value > window[x + 1]):
            continue
        if abs(offset) < cfg.min_move_px or (offset > 0 and not cfg.allow_outward):
            continue
        if value < cfg.min_strength or value < cfg.rel_strength * top:
            continue
        if value < cfg.cur_ratio * local:
            continue
        if best is None or abs(offset) < abs(best[0]):
            best = (offset, x, value)
    if best is None:
        return 0.0, stats
    offset, x, value = best
    a, b = max(0, x - 1), min(len(window), x + 2)
    wts = window[a:b]
    refined = float((np.arange(a, b) * wts).sum() / wts.sum()) - band
    stats.update(raw=refined, strength=value)
    return refined, stats


def snap_rect(gray: np.ndarray, rect: Rect, scale: float, cfg: SnapConfig
              ) -> tuple[Rect, dict[str, float], dict[str, dict[str, float]]]:
    cx, cy, w, h, angle = (float(v) for v in rect)
    scx, scy, sw, sh = cx * scale, cy * scale, w * scale, h * scale
    moves = {s: 0.0 for s in SIDES}
    if sw < 30 or sh < 30:
        return (cx, cy, w, h, angle), moves, {}
    size = float(np.sqrt(sw * sh))
    band = int(round(min(cfg.max_search_px, max(cfg.min_search_px, cfg.search_frac * size))))
    margin = band + cfg.grad_halfwidth + 3
    patch = _patch(gray, scx, scy, sw, sh, angle, margin)
    pw, ph = int(round(sw)), int(round(sh))
    # outward offsets in px for each side (positive = box grows)
    out = {s: 0.0 for s in SIDES}
    stat: dict[str, dict[str, float]] = {}
    # each strip has rows along the side and columns running outward from the box
    cases = {
        "l": (patch[:, ::-1], patch.shape[1] - 1 - margin),
        "r": (patch, margin + pw),
        "t": (patch.T[:, ::-1], patch.shape[0] - 1 - margin),
        "b": (patch.T, margin + ph),
    }
    for side, (strip, centre) in cases.items():
        profile = _edge_profile(strip, cfg)
        # the box edge lies between pixels margin-1 and margin; centre is the index of the
        # pixel just inside, shift by -0.5 convention is irrelevant at this tolerance
        offset, stat[side] = _decide(profile, int(centre), band, cfg)
        out[side] = offset
    moves = out
    nw = sw + out["l"] + out["r"]
    nh = sh + out["t"] + out["b"]
    if nw < cfg.max_shrink * sw or nh < cfg.max_shrink * sh or nw < 4 or nh < 4:
        return (cx, cy, w, h, angle), {s: 0.0 for s in SIDES}, stat
    ux, uy = _axes(angle)
    c = np.array([scx, scy]) + ux * (out["r"] - out["l"]) / 2 + uy * (out["b"] - out["t"]) / 2
    return (float(c[0] / scale), float(c[1] / scale), float(nw / scale), float(nh / scale),
            angle), moves, stat


def snap_rects(image_bgr: np.ndarray, rects: list[list[float]] | list[Rect], *,
               cfg: SnapConfig | None = None, **overrides: float
               ) -> tuple[list[list[float]], dict]:
    """Snap every side of every rect; returns (new rects, info).

    ``info`` holds ``moves`` (per rect, per side px delta in full-resolution pixels,
    positive = box grew), ``sides_moved`` and ``sides_total``. Keyword overrides
    replace ``SnapConfig`` fields (e.g. ``search_frac=0.02``).
    """
    cfg = cfg or SnapConfig()
    if overrides:
        cfg = SnapConfig(**{**cfg.__dict__, **overrides})
    gray, scale = _gray_work(image_bgr, cfg.work_max)
    result, all_moves, all_stats = [], [], []
    for rect in rects:
        new, moves, stat = snap_rect(gray, tuple(rect), scale, cfg)  # type: ignore[arg-type]
        result.append([round(v, 2) for v in new])
        all_moves.append({s: round(m / scale, 2) for s, m in moves.items()})
        all_stats.append(stat)
    moved = sum(1 for m in all_moves for v in m.values() if v)
    return result, {"moves": all_moves, "stats": all_stats, "sides_moved": moved, "sides_total": 4 * len(rects)}
