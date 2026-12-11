"""Grid + zoom photo detection through OpenRouter (see docs/specs/agent-prelabeling.md).

A vision model reads numbers off an image far better than it estimates pixel positions.
The pipeline therefore never asks for coordinates of a bare image:

1. Overview call: the whole scan at 1500 px with a yellow grid whose red labels are
   ORIGINAL pixel coordinates; the model returns four corners per print.
2. Refine call(s): one zoomed crop per print (quad bounds + margin, finer grid, the
   current quad in magenta), up to ``batch_size`` crops per request; the model corrects
   the corners or flags the crop as not a print. Further rounds only re-check prints whose
   corners moved by more than ``move_threshold`` of the print size.
3. ``cv2.minAreaRect`` of each quad gives the rotated rectangle the other detectors return.

All network plumbing (retries, cache directory, config) is shared with ``llm_detector``.
"""

from __future__ import annotations

import hashlib
import json
import math
import os
import re
import threading
import time
from dataclasses import dataclass, field
from typing import Any

import cv2
import numpy as np
from PIL import Image

from . import gridzoom_presets
from .detector import DetectedRegion
from .llm_detector import (
    _CACHE_VERSION,
    DEFAULT_MAX_RETRIES,
    OPENROUTER_ENDPOINT,
    OpenRouterConfigurationError,
    OpenRouterDetectionError,
    _cache_dir,
    _cache_enabled,
    _lock_for_cache_key,
    _post_json,
    _write_cache,
)

OVERVIEW_SIDE = 1500
REFINE_SIDE = 1100
CROP_MARGIN = 0.08
CROP_PAD = 15
GRID_STEPS = (5, 10, 20, 25, 50, 100, 200, 250, 500, 1000, 2000)
DEFAULT_BATCH_SIZE = 6
DEFAULT_EXTRA_ROUNDS = 1
DEFAULT_MOVE_THRESHOLD = 0.01
_CACHE_PREFIX = "gz-"

TARGET_DEFINITION = """TARGET DEFINITION (follow exactly)
- One box per photographic print. The box marks the INNER PHOTOGRAPHIC IMAGE. Exclude white or
  cream print borders and scalloped edges, photo corners and tape, captions and the album page.
- Photos printed in newspaper or magazine clippings (halftone) count as photos: box the printed
  picture, not the caption or the clipping paper.
- Borderless prints: box the whole print. Rounded corners still count as the print.
- A print seen through a cut-out mat or window, oval or rectangular: box the visible window
  opening.
- Ignore handwriting and printed text, drawings and paintings, empty sleeves or frames, colour
  targets and rulers at the scan edge, prints only faintly visible through another sheet, and a
  facing page that is cut off at the scan edge and holds no full print. A full print that is
  fully visible does count.
- A print may be slightly rotated or trapezoidal (hand-trimmed). Give its real corners."""

_COORDINATES = """The image has a yellow grid. The red numbers are ORIGINAL pixel coordinates: x is
labelled along the top and bottom edges, y along the left and right edges. Read coordinates off
those labels and interpolate between grid lines; do not rescale. Give corners in the order
top-left, top-right, bottom-right, bottom-left, as [x, y] pairs in original pixel coordinates."""

OVERVIEW_PROMPT = f"""You label scans of album and scrapbook pages. Find every photographic print on
this page.

{TARGET_DEFINITION}

{_COORDINATES}

Reply with JSON only, in this shape:
{{"prints": [{{"corners": [[x, y], [x, y], [x, y], [x, y]], "note": "short judgement call"}}],
 "page_note": "one short line about the page, or an empty string"}}
Use an empty list when the page holds no prints."""

REFINE_PROMPT = f"""You are refining photo boxes on zoomed crops of a scanned album page. Each crop
shows one print with the CURRENT quad drawn as a thin magenta line.

{TARGET_DEFINITION}

{_COORDINATES}

For every crop, compare each of the 4 sides of the magenta quad with the real edge of the inner
image and correct each corner to within about 0.5% of the image size. If the crop does not show a
real print under the target definition, set "is_print" to false.

Reply with JSON only, in this shape, one entry per crop and using the crop's index:
{{"crops": [{{"index": 0, "is_print": true, "corners": [[x, y], [x, y], [x, y], [x, y]],
 "note": "short"}}]}}"""

_OVERVIEW_FORMAT = {"type": "json_object"}


class GridZoomError(OpenRouterDetectionError):
    """The grid+zoom pipeline could not produce a usable answer."""


# --- configuration -----------------------------------------------------------------


def gridzoom_model() -> str:
    """Overview model of the server default preset (env-configured models, else Opus)."""
    return gridzoom_presets.resolve_preset(None).overview


def gridzoom_refine_model() -> str:
    """Refine model of the server default preset."""
    return gridzoom_presets.resolve_preset(None).refine


def gridzoom_cost_per_image(preset_id: str | None = None) -> float:
    """Per-page estimate (USD) for a preset id, or the server default preset."""
    return gridzoom_presets.preset_cost_usd(gridzoom_presets.resolve_preset(preset_id))


def options_for_preset(preset_id: str | None) -> GridZoomOptions:
    """Options pinned to an allowlisted preset; unknown ids raise ``GridZoomPresetError``."""
    preset = gridzoom_presets.resolve_preset(preset_id)
    return GridZoomOptions(model=preset.overview, refine_model=preset.refine)


# --- rendering (shared with scripts/label_tool.py) ---------------------------------


def render(img: np.ndarray, box: tuple[int, int, int, int], quads=(), max_side: int = OVERVIEW_SIDE):
    """Crop ``box`` (x0, y0, x1, y1 in original pixels) of a BGR image, scale to ``max_side``
    and draw the coordinate grid (labels in ORIGINAL pixels) plus any quads in magenta."""
    x0, y0, x1, y1 = box
    sub = img[y0:y1, x0:x1]
    s = max_side / max(sub.shape[:2])
    sub = cv2.resize(sub, None, fx=s, fy=s,
                     interpolation=cv2.INTER_AREA if s < 1 else cv2.INTER_CUBIC)
    h, w = sub.shape[:2]
    span = max(x1 - x0, y1 - y0)
    step = next(v for v in GRID_STEPS if span / v <= 14)
    font = cv2.FONT_HERSHEY_SIMPLEX

    def label(txt, org):
        cv2.putText(sub, txt, org, font, 0.5, (0, 0, 0), 3)
        cv2.putText(sub, txt, org, font, 0.5, (0, 0, 255), 1)

    for gx in range((x0 // step + 1) * step, x1, step):
        x = int((gx - x0) * s)
        cv2.line(sub, (x, 0), (x, h), (0, 230, 255), 1)
        label(str(gx), (x + 2, 14))
        label(str(gx), (x + 2, h - 4))
    for gy in range((y0 // step + 1) * step, y1, step):
        y = int((gy - y0) * s)
        cv2.line(sub, (0, y), (w, y), (0, 230, 255), 1)
        label(str(gy), (2, y - 3))
        label(str(gy), (w - 46, y - 3))
    for quad in quads:
        pts = ((np.array(quad, float) - [x0, y0]) * s).astype(int)
        cv2.polylines(sub, [pts], True, (255, 0, 255), 1)
    return sub


def crop_box(quad, width: int, height: int, margin: float = CROP_MARGIN) -> tuple[int, int, int, int]:
    """Refine crop: quad bounds + ``margin`` of the print size + 15 px, clamped to the image."""
    arr = np.array(quad, float)
    m = margin * max(np.ptp(arr[:, 0]), np.ptp(arr[:, 1])) + CROP_PAD
    return (int(max(0, arr[:, 0].min() - m)), int(max(0, arr[:, 1].min() - m)),
            int(min(width, arr[:, 0].max() + m)), int(min(height, arr[:, 1].max() + m)))


def fit_rects(quads) -> list[list[float]]:
    """minAreaRect of each corner quad as [cx, cy, w, h, angle] (the stored label format)."""
    rects = []
    for quad in quads:
        (cx, cy), (w, h), angle = cv2.minAreaRect(np.array(quad, np.float32))
        rects.append([round(cx, 1), round(cy, 1), round(w, 1), round(h, 1), round(angle, 2)])
    return rects


def _png(array: np.ndarray) -> bytes:
    ok, encoded = cv2.imencode(".png", array)
    if not ok:  # pragma: no cover - cv2 only fails on absurd shapes
        raise GridZoomError("could not encode a grid image")
    return encoded.tobytes()


def _jpeg(array: np.ndarray) -> bytes:
    ok, encoded = cv2.imencode(".jpg", array, [cv2.IMWRITE_JPEG_QUALITY, 90])
    if not ok:  # pragma: no cover
        raise GridZoomError("could not encode a grid image")
    return encoded.tobytes()


def _to_bgr(image: Image.Image) -> np.ndarray:
    return cv2.cvtColor(np.asarray(image.convert("RGB")), cv2.COLOR_RGB2BGR)


# --- parsing ------------------------------------------------------------------------


def _message_json(response: dict[str, Any]) -> dict[str, Any]:
    """Decode the JSON object of a chat response (tolerates fences and surrounding prose)."""
    try:
        message = response["choices"][0]["message"]
        parsed = message.get("parsed")
        if isinstance(parsed, dict):
            return parsed
        content = message["content"]
    except (KeyError, IndexError, TypeError, AttributeError) as exc:
        raise GridZoomError("OpenRouter returned an invalid response") from exc
    if isinstance(content, dict):
        return content
    if isinstance(content, list):
        content = "".join(p.get("text", "") for p in content if isinstance(p, dict))
    if not isinstance(content, str):
        raise GridZoomError("OpenRouter returned invalid structured output")
    text = re.sub(r"^```(?:json)?\s*|\s*```$", "", content.strip())
    for candidate in (text, text[text.find("{"): text.rfind("}") + 1]):
        try:
            decoded = json.loads(candidate)
        except (json.JSONDecodeError, ValueError):
            continue
        if isinstance(decoded, dict):
            return decoded
    raise GridZoomError("OpenRouter returned invalid structured output")


def parse_corners(raw: Any, width: int, height: int) -> list[list[float]] | None:
    """Four finite [x, y] corners clamped to the image, or None when unusable."""
    if not isinstance(raw, (list, tuple)) or len(raw) != 4:
        return None
    points = []
    for point in raw:
        try:
            if isinstance(point, dict):
                x, y = float(point["x"]), float(point["y"])
            else:
                x, y = float(point[0]), float(point[1])
        except (KeyError, IndexError, TypeError, ValueError):
            return None
        if not (math.isfinite(x) and math.isfinite(y)):
            return None
        points.append([min(max(x, 0.0), float(width)), min(max(y, 0.0), float(height))])
    if cv2.contourArea(cv2.convexHull(np.array(points, np.float32))) < 4.0:
        return None
    return points


def parse_overview(response: dict[str, Any], width: int, height: int) -> tuple[list[dict], str]:
    data = _message_json(response)
    prints = data.get("prints")
    if not isinstance(prints, list):
        raise GridZoomError("grid+zoom overview response had no 'prints' list")
    found = []
    for entry in prints:
        corners = parse_corners(entry.get("corners") if isinstance(entry, dict) else None,
                                width, height)
        if corners:
            found.append({"corners": corners, "note": str(entry.get("note") or "")[:300]})
    return found, str(data.get("page_note") or "")[:500]


def parse_refine(response: dict[str, Any], width: int, height: int) -> dict[int, dict]:
    """crop index -> {"corners": quad|None, "is_print": bool, "note": str}."""
    data = _message_json(response)
    crops = data.get("crops")
    if not isinstance(crops, list):
        raise GridZoomError("grid+zoom refine response had no 'crops' list")
    out: dict[int, dict] = {}
    for entry in crops:
        if not isinstance(entry, dict):
            continue
        try:
            index = int(entry["index"])
        except (KeyError, TypeError, ValueError):
            continue
        out[index] = {"corners": parse_corners(entry.get("corners"), width, height),
                      "is_print": entry.get("is_print", True) is not False,
                      "note": str(entry.get("note") or "")[:300]}
    return out


# --- network ------------------------------------------------------------------------


@dataclass
class CallUsage:
    kind: str
    model: str
    cached: bool = False
    prompt_tokens: int | None = None
    completion_tokens: int | None = None
    cost_usd: float | None = None
    seconds: float = 0.0


@dataclass
class GridZoomResult:
    quads: list[list[list[float]]] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)
    page_note: str = ""
    calls: list[CallUsage] = field(default_factory=list)
    refine_rounds: int = 0
    runtime: float = 0.0

    models: dict[str, str] = field(default_factory=dict)

    @property
    def cost_usd(self) -> float | None:
        """Total actual cost; cache hits count as 0, None when a paid call reported no cost."""
        if not self.calls or any(c.cost_usd is None for c in self.calls):
            return None
        return round(sum(c.cost_usd or 0.0 for c in self.calls), 6)

    def summary(self) -> dict[str, Any]:
        prompt = sum(c.prompt_tokens or 0 for c in self.calls)
        completion = sum(c.completion_tokens or 0 for c in self.calls)
        return {"detector": "gridzoom", "models": dict(self.models),
                "requests": sum(1 for c in self.calls if not c.cached),
                "cached_requests": sum(1 for c in self.calls if c.cached),
                "tokens": {"prompt": prompt, "completion": completion},
                "prompt_tokens": prompt, "completion_tokens": completion,
                "cost_usd": self.cost_usd,
                "cached": bool(self.calls) and all(c.cached for c in self.calls),
                "refine_rounds": self.refine_rounds, "runtime": round(self.runtime, 3)}


@dataclass
class GridZoomOptions:
    api_key: str | None = None
    model: str | None = None
    refine_model: str | None = None
    endpoint: str = OPENROUTER_ENDPOINT
    timeout: float = 180.0
    max_retries: int = DEFAULT_MAX_RETRIES
    use_cache: bool | None = None
    batch_size: int = DEFAULT_BATCH_SIZE
    extra_rounds: int = DEFAULT_EXTRA_ROUNDS
    move_threshold: float = DEFAULT_MOVE_THRESHOLD
    json_mode: bool = True


def _data_url(png: bytes) -> str:
    import base64
    return "data:image/png;base64," + base64.b64encode(png).decode("ascii")


def build_payload(model: str, prompt: str, images: list[tuple[str, bytes]],
                  json_mode: bool = True) -> dict[str, Any]:
    """Chat payload: the prompt, then per image an optional caption and the image itself."""
    content: list[dict[str, Any]] = [{"type": "text", "text": prompt}]
    for caption, png in images:
        if caption:
            content.append({"type": "text", "text": caption})
        content.append({"type": "image_url",
                        "image_url": {"url": _data_url(png), "detail": "high"}})
    payload: dict[str, Any] = {
        "model": model, "temperature": 0, "max_tokens": 4096,
        "usage": {"include": True},
        "messages": [{"role": "user", "content": content}],
    }
    if json_mode:
        payload["response_format"] = _OVERVIEW_FORMAT
    return payload


def _call_key(kind: str, model: str, endpoint: str, prompt: str,
              images: list[tuple[str, bytes]], json_mode: bool) -> str:
    digest = hashlib.sha256()
    digest.update(json.dumps({"v": _CACHE_VERSION, "kind": kind, "model": model,
                              "endpoint": endpoint, "prompt": prompt, "json": json_mode,
                              "captions": [c for c, _ in images]},
                             sort_keys=True).encode())
    for _caption, png in images:
        digest.update(b"\0")
        digest.update(png)
    return _CACHE_PREFIX + digest.hexdigest()


def _read_cache(key: str) -> dict[str, Any] | None:
    try:
        value = json.loads((_cache_dir() / f"{key}.json").read_text())
        response = value.get("response") if isinstance(value, dict) else None
        if not isinstance(response, dict) or value.get("version") != _CACHE_VERSION:
            return None
        _message_json(response)
        return response
    except (OSError, ValueError, OpenRouterDetectionError):
        return None


def _usage_of(response: dict[str, Any], kind: str, model: str, cached: bool,
              seconds: float) -> CallUsage:
    usage = response.get("usage") if isinstance(response.get("usage"), dict) else {}

    def number(name, cast):
        try:
            return cast(usage[name])
        except (KeyError, TypeError, ValueError):
            return None

    return CallUsage(kind=kind, model=model, cached=cached,
                     prompt_tokens=number("prompt_tokens", int),
                     completion_tokens=number("completion_tokens", int),
                     cost_usd=0.0 if cached else number("cost", float), seconds=seconds)


def _call(kind: str, model: str, prompt: str, images: list[tuple[str, bytes]],
          options: GridZoomOptions, api_key: str, validate) -> tuple[Any, CallUsage]:
    """One cached chat call. ``validate(response)`` parses it; a bad response is never cached."""
    cache_on = _cache_enabled() if options.use_cache is None else options.use_cache
    json_mode = options.json_mode
    key = _call_key(kind, model, options.endpoint, prompt, images, json_mode)
    start = time.perf_counter()
    with _lock_for_cache_key(key):
        response = _read_cache(key) if cache_on else None
        cached = response is not None
        if response is None:
            try:
                response = _post_json(build_payload(model, prompt, images, json_mode), api_key,
                                      options.endpoint, options.timeout,
                                      max(0, options.max_retries), "ScanSplitter grid+zoom")
            except OpenRouterDetectionError as exc:
                if not (json_mode and "(400)" in str(exc)):
                    raise
                # Some models reject response_format; retry once without it.
                response = _post_json(build_payload(model, prompt, images, False), api_key,
                                      options.endpoint, options.timeout,
                                      max(0, options.max_retries), "ScanSplitter grid+zoom")
            parsed = validate(response)
            if cache_on:
                _write_cache(key, response)
        else:
            parsed = validate(response)
    return parsed, _usage_of(response, kind, model, cached, time.perf_counter() - start)


# --- pipeline -----------------------------------------------------------------------


def _moved_fraction(old, new) -> float:
    """Largest corner displacement as a fraction of the old print size."""
    old_a, new_a = np.array(old, float), np.array(new, float)
    size = max(np.ptp(old_a[:, 0]), np.ptp(old_a[:, 1]), 1.0)
    return float(np.max(np.linalg.norm(old_a - new_a, axis=1)) / size)


def _refine_images(bgr: np.ndarray, quads, indices, width, height):
    images = []
    for index in indices:
        box = crop_box(quads[index], width, height)
        if box[2] - box[0] < 2 or box[3] - box[1] < 2:
            continue
        crop = render(bgr, box, [quads[index]], max_side=REFINE_SIDE)
        caption = (f"Crop index {index}: x {box[0]}..{box[2]}, y {box[1]}..{box[3]} "
                   "(original pixels)")
        images.append((index, caption, _png(crop)))
    return images


def overview_request(image: Image.Image) -> tuple[str, list[tuple[str, bytes]]]:
    bgr = _to_bgr(image)
    h, w = bgr.shape[:2]
    return OVERVIEW_PROMPT, [(f"Overview of the page, original size {w}x{h} px.",
                              _png(render(bgr, (0, 0, w, h), max_side=OVERVIEW_SIDE)))]


def run_gridzoom(image: Image.Image, options: GridZoomOptions | None = None) -> GridZoomResult:
    """Run the full overview + refine pipeline on one page image."""
    options = options or GridZoomOptions()
    api_key = (options.api_key or os.environ.get("OPENROUTER_API_KEY", "")).strip()
    if not api_key:
        raise OpenRouterConfigurationError("OPENROUTER_API_KEY is not configured")
    overview_model = options.model or gridzoom_model()
    refine_model = options.refine_model or options.model or gridzoom_refine_model()
    started = time.perf_counter()
    bgr = _to_bgr(image)
    height, width = bgr.shape[:2]
    result = GridZoomResult(models={"overview": overview_model, "refine": refine_model})

    prompt, images = overview_request(image)
    (prints, page_note), usage = _call(
        "overview", overview_model, prompt, images, options, api_key,
        lambda response: parse_overview(response, width, height))
    result.calls.append(usage)
    result.page_note = page_note
    quads = [p["corners"] for p in prints]
    notes = [p["note"] for p in prints]

    pending = list(range(len(quads)))
    rounds = 0
    while pending and rounds < 1 + max(0, options.extra_rounds):
        rounds += 1
        moved: list[int] = []
        dropped: set[int] = set()
        for start in range(0, len(pending), max(1, options.batch_size)):
            chunk = pending[start: start + max(1, options.batch_size)]
            rendered = _refine_images(bgr, quads, chunk, width, height)
            if not rendered:
                continue
            captions = [(caption, png) for _i, caption, png in rendered]
            answers, usage = _call(
                "refine", refine_model, REFINE_PROMPT, captions, options, api_key,
                lambda response: parse_refine(response, width, height))
            result.calls.append(usage)
            for position, (index, _caption, _png_bytes) in enumerate(rendered):
                # The model is told the original index; tolerate crop-position numbering too.
                answer = answers.get(index) or answers.get(position)
                if answer is None:
                    continue
                if not answer["is_print"]:
                    dropped.add(index)
                    if answer["note"]:
                        notes[index] = answer["note"]
                    continue
                if answer["corners"] is None:
                    continue
                if _moved_fraction(quads[index], answer["corners"]) > options.move_threshold:
                    moved.append(index)
                quads[index] = answer["corners"]
                if answer["note"]:
                    notes[index] = answer["note"]
        if dropped:
            keep = [i for i in range(len(quads)) if i not in dropped]
            remap = {old: new for new, old in enumerate(keep)}
            quads = [quads[i] for i in keep]
            notes = [notes[i] for i in keep]
            moved = [remap[i] for i in moved if i in remap]
        pending = moved
    result.refine_rounds = rounds
    result.quads = quads
    result.notes = notes
    result.runtime = time.perf_counter() - started
    return result


# --- DetectedRegion output ----------------------------------------------------------

_LAST = threading.local()


def pop_last_result() -> GridZoomResult | None:
    """The result of this thread's most recent ``detect_photos_gridzoom`` call, once."""
    result = getattr(_LAST, "result", None)
    _LAST.result = None
    return result


def regions_from_quads(quads, image_size: tuple[int, int], min_area_ratio: float,
                       max_area_ratio: float) -> list[DetectedRegion]:
    width, height = image_size
    regions: list[DetectedRegion] = []
    for quad in quads:
        points = np.array(quad, np.float32)
        rectangle = cv2.minAreaRect(points)
        rect_w, rect_h = rectangle[1]
        area = float(rect_w * rect_h)
        ratio = area / (width * height)
        if not min_area_ratio <= ratio <= max_area_ratio:
            continue
        x, y, bw, bh = cv2.boundingRect(cv2.boxPoints(rectangle))
        regions.append(DetectedRegion(
            center=(float(rectangle[0][0]), float(rectangle[0][1])),
            size=(float(rect_w), float(rect_h)), angle=float(rectangle[2]),
            area=area, area_ratio=ratio, x=max(0, x), y=max(0, y),
            width=min(width - max(0, x), bw), height=min(height - max(0, y), bh)))
    row = max(1, round(height * 0.05))
    regions.sort(key=lambda r: (r.y // row, r.x))
    return regions


def detect_photos_gridzoom(
    image: Image.Image, min_area_ratio: float = 0.02, max_area_ratio: float = 0.80,
    *, options: GridZoomOptions | None = None, **overrides: Any,
) -> list[DetectedRegion]:
    """Detector entry point matching the other detectors' signature."""
    options = options or GridZoomOptions()
    for name, value in overrides.items():
        setattr(options, name, value)
    result = run_gridzoom(image, options)
    _LAST.result = result
    return regions_from_quads(result.quads, image.size, min_area_ratio, max_area_ratio)
