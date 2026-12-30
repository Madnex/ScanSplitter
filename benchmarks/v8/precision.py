"""Refine local edges and allow one larger repair when other prints support it."""

import numpy as np

from benchmarks.v8 import boundary, page_evidence

# Leave context beyond the search window for the dilated convolutions.
CONTEXT = 40
WIDE = 180


def _breaks_alignment(box, proposal, peers, dimension):
    """Project center shifts onto the moving side's normal, including for tilted prints."""
    shift = np.subtract(proposal[:2], box[:2])
    length = np.linalg.norm(shift)
    distance = (peers[:, :2] - box[:2]) @ (shift / length)
    aligned = abs(distance) < 0.25 * dimension
    worse = abs(distance - length) > abs(distance) + 0.03 * dimension
    return np.any(aligned & worse)


def refine(boxes, logits):
    """Offsets refer to the original boxes throughout, even for the second search."""
    center = logits.shape[-1] // 2
    local = logits[..., center - boundary.RADIUS : center + boundary.RADIUS + 1]
    offsets = boundary.offsets(local, dead_zone=0)
    narrow = [boundary.move(b, d) for b, d in zip(boxes, offsets, strict=True)]
    if len(boxes) < 2:
        return narrow
    result = narrow.copy()
    grid = np.arange(-WIDE, WIDE + 1)
    for i, box in enumerate(narrow):
        peers = np.array(narrow[:i] + narrow[i + 1 :])
        best = 2.0
        for side, profile in enumerate(logits[i]):
            axis = side // 2
            # A landscape print can serve as a reference for a portrait print.
            error = abs(peers[:, 2:4] / box[3 - axis] - 1)
            similar = error.min(1) < 0.12
            if not similar.any():
                continue
            reference = peers[np.arange(len(peers)), 3 - error.argmin(1)][similar]
            change = (grid - offsets[i, side]) * boundary.STEP
            dimension = box[2 + axis] + change * boxes[i][2 + axis]
            match = np.exp(-0.5 * ((dimension[:, None] / reference - 1) / 0.045) ** 2)
            support = np.sort(match, axis=1)[:, -3:].mean(1)
            evidence = profile[center + grid]
            score = evidence + 3 * support - 5 * abs(change)
            k = score.argmax()
            gain = score[k] - score[abs(change) <= 0.02].max()
            if gain <= best or support[k] < 0.5 or evidence[k] < 1 or abs(change[k]) < 0.045:
                continue
            moves = offsets[i].copy()
            moves[side] = grid[k]
            proposal = boundary.move(boxes[i], moves)
            if change[k] > 0 and _breaks_alignment(box, proposal, peers[similar], box[2 + axis]):
                continue
            if any(
                page_evidence.overlap(proposal, v) > 0.09 for j, v in enumerate(result) if j != i
            ):
                continue
            best, result[i] = gain, proposal
    return result


def adjust(edge, tilt, gray, boxes):
    import torch

    if not boxes:
        return []
    radius = (WIDE if len(boxes) > 1 else boundary.RADIUS) + CONTEXT
    samples = np.concatenate([boundary.profiles(gray, b, radius) for b in boxes])
    with torch.inference_mode():
        x = torch.from_numpy(samples)
        logits = (edge(x) + tilt(x)) * 0.5
        return refine(boxes, logits.reshape(len(boxes), 4, -1).numpy())
