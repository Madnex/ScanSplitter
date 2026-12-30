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
    foreground = (cv2.absdiff(blur, paper).max(2) > 32).astype("uint8")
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
    from benchmarks.v8.verifier import pool

    if not 1 <= len(boxes) <= 10:
        return boxes
    extra = proposals(image, boxes)
    context = []
    for b in boxes + extra:
        row = pool(features, b, image.shape[1::-1])
        context.append(row @ page_weights[:-1] + page_weights[-1] if row is not None else None)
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
