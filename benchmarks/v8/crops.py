"""Score individual regions with a closer view of the same frozen encoder."""

import cv2
import numpy as np

SIDE = 140


def patch(image, box):
    x, y, w, h, t = box
    a = np.deg2rad(t)
    u, v = np.cos(a), np.sin(a)
    m = np.array([[w * u, -h * v], [w * v, h * u]]) / SIDE
    transform = np.column_stack([m, np.array([x, y]) - m @ np.full(2, (SIDE - 1) / 2)])
    rgb = cv2.warpAffine(
        image,
        transform,
        (SIDE, SIDE),
        flags=cv2.WARP_INVERSE_MAP | cv2.INTER_LINEAR,
        borderMode=cv2.BORDER_REPLICATE,
    )
    return rgb[:, :, ::-1]


def embed(net, patches, device="cpu"):
    import torch

    from benchmarks.v8.inference import extract

    with torch.inference_mode():
        images = torch.from_numpy(np.stack(patches)).to(device)
        return extract(net, images).mean((2, 3)).cpu().numpy()


def proposals(image, boxes):
    from benchmarks.v8.page_evidence import overlap

    h, w = image.shape[:2]
    # Close small gaps along irregular cut edges without joining nearby handwriting.
    blur = cv2.GaussianBlur(image, (5, 5), 1)
    edges = cv2.Canny(blur, 35, 85)
    mask = cv2.morphologyEx(edges, cv2.MORPH_CLOSE, np.ones((5, 5), "uint8"))
    contours, _ = cv2.findContours(mask, cv2.RETR_LIST, cv2.CHAIN_APPROX_SIMPLE)
    # Low-contrast silhouettes can have incomplete edges. Estimate the local
    # paper color on a coarse grid so small foreground objects disappear.
    small = cv2.resize(blur, (48, 48), interpolation=cv2.INTER_AREA)
    paper = cv2.resize(cv2.medianBlur(small, 11), (w, h))
    foreground = cv2.bitwise_not(cv2.inRange(cv2.absdiff(blur, paper), (0, 0, 0), (32, 32, 32)))
    solid = cv2.morphologyEx(foreground, cv2.MORPH_CLOSE, np.ones((7, 7), "uint8"))
    more, _ = cv2.findContours(solid, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
    found = []
    for c in (*contours, *more):
        x, y, bw, bh = cv2.boundingRect(c)
        ratio = bw * bh / (w * h)
        if not 0.001 <= ratio <= 0.02 or min(bw, bh) < 0.35 * max(bw, bh):
            continue
        if min(x, y, w - x - bw, h - y - bh) < 3 or cv2.contourArea(c) < 0.42 * bw * bh:
            continue
        b = [x + bw / 2, y + bh / 2, bw, bh, 0.0]
        if any(overlap(b, v) > 0.08 for v in boxes):
            continue
        if isolated(image, b):
            found.append(b)
    result = []
    for b in sorted(found, key=lambda b: b[2] * b[3], reverse=True):
        if all(overlap(b, v) < 0.4 for v in result):
            result.append(b)
    return result[:16]


def distinct(image, b, step):
    """Compare the core with the paper one feature cell outside the candidate."""
    x, y, bw, bh, _ = b
    im = image[
        max(0, round(y - bh / 2 - step)) : round(y + bh / 2 + step),
        max(0, round(x - bw / 2 - step)) : round(x + bw / 2 + step),
    ]
    rim = np.concatenate(
        [edge.reshape(-1, 3) for edge in (im[:4], im[-4:], im[:, :4], im[:, -4:])]
    ).astype("f")
    bg = np.median(rim, axis=0)
    noise = np.median(abs(rim - bg).max(1))
    core = image[round(y - bh / 3) : round(y + bh / 3), round(x - bw / 3) : round(x + bw / 3)]
    return core.size > 0 and noise < 25 and np.median(abs(core - bg).max(2)) > 50


def semantic(image, heat, occupied):
    """Find photo-like islands missed by the inset mask and closed contours."""
    from benchmarks.v8.page_evidence import overlap

    h, w = image.shape[:2]
    step = max(h, w) / len(heat)
    mask = (heat > 1).astype("uint8")
    mask[round(h / step) :] = 0
    mask[:, round(w / step) :] = 0
    _, _, stats, _ = cv2.connectedComponentsWithStats(mask)
    out = []
    for x, y, bw, bh, n in stats[1:]:
        if n < 5 or min(bw, bh) < 2 or min(bw, bh) < 0.32 * max(bw, bh) or n < 0.4 * bw * bh:
            continue
        if min(x, y) < 1 or (x + bw) * step >= w or (y + bh) * step >= h:
            continue
        b = [(x + bw / 2) * step, (y + bh / 2) * step, bw * step, bh * step, 0.0]
        if b[2] * b[3] < 0.001 * w * h or not distinct(image, b, step):
            continue
        # Include the partial cells around a small high-confidence core.
        b[2] += step * 0.75
        b[3] += step * 0.75
        if b[2] * b[3] > 0.02 * w * h:
            continue
        if all(overlap(b, v) <= 0.08 for v in occupied + out):
            out.append(b)
        if len(out) == 8:
            break
    return out


def isolated(image, b):
    """Check that the small object stands out against a relatively uniform mount."""
    x, y, bw, bh, _ = b
    x, y = int(x - bw / 2), int(y - bh / 2)
    margin = max(1, round(max(bw, bh) * 0.12))
    left, top = max(0, x - margin), max(0, y - margin)
    patch = image[top : y + bh + margin, left : x + bw + margin]
    mask = np.ones(patch.shape[:2], bool)
    mask[y - top : y - top + bh, x - left : x - left + bw] = False
    rim = patch[mask].astype("f")
    bg = np.median(rim, axis=0)
    noise = np.percentile(abs(rim - bg).max(1), 85)
    contrast = np.median(abs(image[y : y + bh, x : x + bw] - bg).max(2))
    return noise < 32 and contrast > max(32, 2 * noise)


def select(boxes, extra, zoom, context):
    """Require agreement before rejecting a predicted print or adding an isolated one."""
    n = len(boxes)
    keep = boxes.copy()
    if n >= 3 and max(zoom[:n]) > 2:
        keep = []
        for i, b in enumerate(boxes):
            tilt = abs((b[-1] + 45) % 90 - 45)
            if context[i] is not None and zoom[i] < 0 and (context[i] < 0.5 or tilt > 15):
                continue
            keep.append(b)
    for i, b in enumerate(extra, n):
        if context[i] is not None and zoom[i] > 2 and context[i] > 0:
            keep.append(b)
    return keep


def adjust(net, weights, page_weights, features, image, boxes, device="cpu"):
    from benchmarks.v8.verifier import cells

    if not 1 <= len(boxes) <= 10:
        return boxes
    extra = proposals(image, boxes)
    # A linear verifier commutes with average pooling. Score each cell once.
    heat = np.einsum("c,chw->hw", page_weights[:-1], features, dtype=np.float32) + page_weights[-1]
    extra += semantic(image, heat, boxes + extra)
    context = []
    for b in boxes + extra:
        mask = cells(b, image.shape[1::-1])
        context.append(heat[mask].mean() if mask.sum() >= 4 else None)
    return classify(net, weights, image, boxes, extra, context, device)


def classify(net, weights, image, boxes, extra, context, device="cpu"):
    n = len(boxes)
    suspect = n >= 3 and any(
        score is not None and (score < 0.5 or abs((b[-1] + 45) % 90 - 45) > 15)
        for b, score in zip(boxes, context[:n], strict=True)
    )
    if not extra and not suspect:
        return boxes
    patches = [patch(image, b) for b in boxes + extra]
    zoom = embed(net, patches, device) @ weights[:-1] + weights[-1]
    return select(boxes, extra, zoom, context)
