"""Experimental page-level checks on the existing local mask and grayscale scan."""

import cv2
import numpy as np

from benchmarks.v8.geometry import interior_support, proposals
from benchmarks.v8.local import refine
from benchmarks.v8.postprocess import evidence, filter_boxes
from scansplitter.edge_snap import _patch


def empty_page(gray, prob, boxes):
    """Reject featureless scans and weak masks on decorated covers."""
    if not boxes:
        return True
    # Ignore isolated bright specks, scanner bands and high-frequency paper grain.
    small = cv2.resize(gray, (256, 256), interpolation=cv2.INTER_AREA)
    lo, hi = np.percentile(small, [1, 99])
    if hi - lo < 30 and all(evidence(gray, b)[1] < 45 for b in boxes):
        return True
    size = gray.shape[::-1]
    support = max(interior_support(prob, b, size) for b in boxes)
    if support >= 0.85:
        return False
    if np.count_nonzero(prob > 0.95) < 16:
        return True
    return support < 0.70 and all(evidence(gray, b)[2] < 20 for b in boxes)


def area(b):
    return b[2] * b[3]


def overlap(a, b):
    def rect(v):
        return (v[0], v[1]), (v[2], v[3]), v[4]

    _, points = cv2.rotatedRectangleIntersection(rect(a), rect(b))
    if points is None:
        return 0.0
    return cv2.contourArea(cv2.convexHull(points)) / min(area(a), area(b))


def edge_outlier(box, others, size, support):
    """Ignore weak border clutter around a coherent group of prints."""
    x, y, w, h, t = box
    corners = cv2.boxPoints(((x, y), (w, h), t))
    if np.all((corners > 0) & (corners < size)) or support(box) >= 0.76:
        return False
    if any(
        area(v) < area(box) and overlap(box, v) > 0.8 and support(v) > support(box) + 0.1
        for v in others
    ):
        return True
    discordant = sum(abs((t - v[-1] + 45) % 90 - 45) > 25 for v in others)
    return area(box) < 0.5 * np.median([area(v) for v in others]) and discordant >= 0.8 * len(
        others
    )


def separate(gray, prob, boxes, support):
    """Resolve intersecting weak masks only if distinct, sharper cores exist."""
    if len(boxes) != 2 or overlap(*boxes) < 0.05 or max(map(support, boxes)) >= 0.85:
        return boxes
    cores = proposals(prob, gray.shape[::-1], 0.95)
    if len(cores) != 2:
        return boxes
    cores = refine(gray, cores)
    if overlap(*cores) > 0.02:
        return boxes
    remaining = cores.copy()
    for b in boxes:
        matches = [a for a in remaining if overlap(a, b) > 0.9 and 0.25 < area(a) / area(b) < 0.8]
        if len(matches) != 1:
            return boxes
        a = matches[0]
        remaining.remove(a)
        if support(a) < 0.9 or evidence(gray, a)[2] < max(40, 2 * evidence(gray, b)[2]):
            return boxes
    return cores


def recover(gray, prob, boxes):
    """Use neighboring prints as a size and alignment prior for faint masks."""
    size = gray.shape[::-1]

    def support(b):
        return interior_support(prob, b, size)

    if len(boxes) == 1:
        return framed(gray, prob, boxes)
    if len(boxes) == 2:
        return separate(gray, prob, boxes, support)
    if not 4 <= len(boxes) <= 16:
        return boxes
    anchors = [
        b
        for i, b in enumerate(boxes)
        if not edge_outlier(b, boxes[:i] + boxes[i + 1 :], size, support)
    ]
    if len(anchors) < 4 or np.median([support(b) for b in anchors]) >= 0.9:
        return anchors
    dims = np.median([sorted(b[2:4]) for b in anchors], axis=0)
    result = anchors.copy()
    for b in proposals(prob, size, 0.18):
        if np.max(abs(np.array(sorted(b[2:4])) / dims - 1)) > 0.40 or support(b) < 0.20:
            continue
        if not any(min(abs(b[0] - v[0]), abs(b[1] - v[1])) < dims[0] * 0.5 for v in anchors):
            continue
        if any(overlap(b, v) > 0.15 for v in result):
            continue
        a = refine(gray, [b])[0]
        _, contrast, edge = evidence(gray, a)
        if edge <= 25 or contrast <= 65 or any(overlap(a, v) > 0.15 for v in result):
            continue
        if a in filter_boxes(gray, anchors + [a], protect_contrast=True):
            result.append(a)
    return result


def oval(g, b):
    """Require a sharp transition around the fitted ellipse to exclude vignettes."""
    x, y, bw, bh, t = b
    patch = _patch(g, *b, 0)
    h, w = patch.shape
    rim = np.r_[patch[0], patch[-1], patch[:, 0], patch[:, -1]]
    bg = np.median(rim)
    if bg < 140 or min(h, w) < 80:
        return b
    binary = (patch < bg - 18).astype("uint8")
    k = max(3, round(min(h, w) * 0.04))
    contours, _ = cv2.findContours(
        cv2.morphologyEx(binary, cv2.MORPH_CLOSE, np.ones((k, k), "uint8")),
        cv2.RETR_EXTERNAL,
        cv2.CHAIN_APPROX_NONE,
    )
    for c in contours:
        if not 0.18 < cv2.contourArea(c) / patch.size < 0.76:
            continue
        (u, v), (a, d), angle = cv2.fitEllipse(c)
        if min(a, d) < 0.35 * min(h, w) or max(a, d) > max(h, w) * 1.1:
            continue
        z = np.deg2rad(angle)
        dx, dy = c[:, 0, :].T - np.array([[u], [v]])
        radius = np.hypot(
            (dx * np.cos(z) + dy * np.sin(z)) / (a / 2), (dy * np.cos(z) - dx * np.sin(z)) / (d / 2)
        )
        if np.percentile(abs(radius - 1), 90) > 0.07:
            continue
        angles = np.linspace(0, 2 * np.pi, 100, endpoint=False)

        def sample(dilation):
            xx = np.cos(angles) * (a / 2 + dilation)
            yy = np.sin(angles) * (d / 2 + dilation)
            return (
                cv2.remap(
                    patch,
                    (u + xx * np.cos(z) - yy * np.sin(z)).astype("f"),
                    (v + xx * np.sin(z) + yy * np.cos(z)).astype("f"),
                    cv2.INTER_LINEAR,
                    borderMode=cv2.BORDER_REPLICATE,
                )
                .ravel()
                .astype(float)
            )

        strength = sample(4) - sample(-4)
        if np.percentile(strength, 25) < 22:
            continue
        rad = np.deg2rad(t)
        return [
            x + (u - w / 2) * np.cos(rad) - (v - h / 2) * np.sin(rad),
            y + (v - h / 2) * np.cos(rad) + (u - w / 2) * np.sin(rad),
            a,
            d,
            t + angle,
        ]
    return b


def framed(g, p, boxes):
    """Look for a second dark print within a bright rectangular mount."""
    median = float(np.median(g[::5, ::5]))
    if median > 90:
        return boxes
    binary = (cv2.GaussianBlur(g, (0, 0), 1.2) > median + 35).astype("uint8")
    k = max(3, round(max(g.shape) * 0.008))
    mask = cv2.morphologyEx(binary, cv2.MORPH_CLOSE, np.ones((k, k), "uint8"))
    contours, tree = cv2.findContours(mask, cv2.RETR_CCOMP, cv2.CHAIN_APPROX_SIMPLE)
    for i, c in enumerate(contours):
        if tree[0, i, 3] < 0 or cv2.contourArea(c) < 0.05 * g.size:
            continue
        (x, y), (bw, bh), a = cv2.minAreaRect(c)
        if cv2.contourArea(c) < 0.95 * bw * bh or min(bw, bh) < 0.4 * max(bw, bh):
            continue
        b = [x, y, bw, bh, a]
        if overlap(b, boxes[0]) > 0.05 or interior_support(p, b, g.shape[::-1]) < 0.2:
            continue
        bh_i, bw_i = max(1, int(bh * 0.1)), max(1, int(bw * 0.1))
        if evidence(g, b)[2] < 50 or _patch(g, *b, 0)[bh_i:-bh_i, bw_i:-bw_i].std() < 3:
            continue
        return boxes + [b]
    return boxes
