"""Image-only filters for blank mounts and photos behind tissue."""

import numpy as np

from scansplitter.edge_snap import _patch


def evidence(gray, box):
    margin = 20
    patch = _patch(gray, *box, margin).astype(np.float32)
    core = patch[margin:-margin, margin:-margin]
    dark, light = np.percentile(core, [2, 98])
    edges = []
    for strip in (patch, patch[:, ::-1], patch.T, patch.T[:, ::-1]):
        n = len(strip)
        band = strip[n // 4 : 3 * n // 4, : margin * 2]
        edges.append(np.median(np.abs(band[:, 2:] - band[:, :-2]).max(1)))
    return dark, light - dark, np.median(edges)


def filter_boxes(gray, boxes, *, protect_contrast=False):
    if len(boxes) < 2:
        return boxes
    values = [evidence(gray, b) for b in boxes]
    # Tissue flattens blacks and softens boundaries on one side of a spread.
    w = gray.shape[1]
    keep = []
    for box, (black, contrast, edge) in zip(boxes, values, strict=True):
        # High-contrast photographs with bright skies can resemble paper cutouts.
        check_cutout = edge < 35 and not (protect_contrast and contrast > 160)
        if contrast < 45 or (check_cutout and isolated_cutout(gray, box)):
            continue
        side = min(box[0], w - box[0]) / w
        if side < 0.30 and w > gray.shape[0]:
            near = [v for b, v in zip(boxes, values, strict=True) if abs(b[0] - box[0]) < 0.17 * w]
            far = [v for b, v in zip(boxes, values, strict=True) if abs(b[0] - box[0]) > 0.22 * w]
            if far and any(0.32 * w < b[0] < 0.68 * w for b in boxes):
                ref = np.median(far, axis=0)
                region = np.median(near, axis=0)
                if (
                    ref[0] < 68
                    and region[0] > 78
                    and region[0] > ref[0] + 22
                    and region[2] < 55
                    and ref[2] > 1.1 * region[2]
                    and edge < 62
                ):
                    continue
        keep.append(box)
    return keep or boxes


def paired_windows(gray, boxes):
    """Recover a faint portrait's mat using a co-centred companion as a size prior."""
    if len(boxes) != 2:
        return boxes
    result = []
    for box, other in (boxes, boxes[::-1]):
        x, y, w, h, a = box
        ox, oy, ow, oh, oa = other
        if (
            abs(a) < 2
            and abs(oa) < 2
            and ow < oh
            and abs(y - oy) < 0.12 * oh
            and abs(x - ox) > ow
            and w < 0.91 * ow
            and h < 0.91 * oh
            and evidence(gray, box)[2] < 20
        ):
            # Require visible vertical boundaries on both sides at the predicted width.
            patch = _patch(gray, x, oy, ow, oh, oa, 32).astype(np.float32)
            middle = patch[len(patch) // 3 : 2 * len(patch) // 3]
            step = np.abs(middle[:, 2:] - middle[:, :-2])
            line = np.median(step, axis=0)
            if min(line[12:52].max(), line[-52:-12].max()) > 5:
                box = [x, oy, ow, oh, oa]
        result.append(box)
    return result


def inner_oval(gray, box):
    """Look for a complete elliptical opening inside a dark mount."""
    import cv2

    x, y, width, height, a = box
    patch = _patch(gray, *box, 0)
    h, w = patch.shape
    if min(h, w) < 80:
        return box
    rim = np.hstack([patch[h // 4 : 3 * h // 4, : w // 10], patch[h // 4 : 3 * h // 4, -w // 10 :]])
    background = np.median(rim)
    if background > 110 or np.std(rim) > 22:
        return box
    binary = (patch > background + 24).astype(np.uint8)
    k = max(3, round(min(w, h) * 0.03))
    binary = cv2.morphologyEx(binary, cv2.MORPH_CLOSE, np.ones((k, k), np.uint8))
    contours, _ = cv2.findContours(binary, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_NONE)
    for contour in contours:
        area = cv2.contourArea(contour)
        if not 0.2 * patch.size < area < 0.7 * patch.size:
            continue
        left, top, bw, bh = cv2.boundingRect(contour)
        if min(left, top, w - left - bw, h - top - bh) < 0.04 * min(w, h):
            continue
        if not 0.72 < area / (bw * bh) < 0.83:
            continue
        u, v = left + bw / 2, top + bh / 2
        if abs(u - w / 2) > 0.1 * w or abs(v - h / 2) > 0.1 * h:
            continue
        # A true oval follows the ellipse all the way around its perimeter.
        dx, dy = contour[:, 0, :].T
        radius = np.hypot((dx - u) / (bw / 2), (dy - v) / (bh / 2))
        if np.percentile(abs(radius - 1), 90) > 0.10:
            continue
        t = np.deg2rad(a)
        return [
            x + (u - w / 2) * np.cos(t) - (v - h / 2) * np.sin(t),
            y + (v - h / 2) * np.cos(t) + (u - w / 2) * np.sin(t),
            bw,
            bh,
            a,
        ]
    return box


def isolated_cutout(gray, box):
    """Irregular silhouette on bare paper without a rectangular image boundary."""
    import cv2

    patch = _patch(gray, *box, 0)
    h, w = patch.shape
    paper = np.median(np.r_[patch[0], patch[-1], patch[:, 0], patch[:, -1]])
    if paper < 200:
        return False
    ink = (patch < paper - 24).astype(np.uint8)
    closed = cv2.morphologyEx(ink, cv2.MORPH_CLOSE, np.ones((7, 7), np.uint8))
    parts, _ = cv2.findContours(closed, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_NONE)
    if not parts:
        return False
    main = max(parts, key=cv2.contourArea)
    _, _, bw, bh = cv2.boundingRect(main)
    return (
        bw > 0.8 * w
        and bh > 0.8 * h
        and cv2.contourArea(main) < 0.65 * bw * bh
        and np.mean(np.abs(patch.astype(np.float32) - paper) < 12) > 0.4
    )
