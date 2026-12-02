"""LLM hybrid detector: a vision model finds the prints, local code places the edges.

One request per scan: the model sees the whole scan with a labelled coordinate grid
(original pixel coordinates) and returns four corners per print as JSON. Each box is
then moved onto the image evidence by ``box_refine`` (snap to the strongest straight
edge, then inner-edge tightening), without any further network call.

Providers:

- ``anthropic``: the Anthropic Messages API with the user's own API key.
  Default model ``claude-haiku-5-5``.
- ``openrouter``: OpenRouter chat completions. Default model ``anthropic/claude-haiku-5.5``.

Keys come from ``OPENROUTER_API_KEY`` / ``ANTHROPIC_API_KEY`` or the system keychain
(``credentials.save_ai_key``: settings UI or ``scansplitter ai-key set``).

Responses are cached on disk (same cache directory as ``llm_detector``), keyed by the
request identity and the image bytes, so re-running a scan costs nothing.

Spec: ``docs/specs/llm-hybrid-detector.md``.
"""

from __future__ import annotations

import base64
import hashlib
import json
import os
import time
import urllib.error
import urllib.request
import uuid
from dataclasses import dataclass, field
from typing import Any

import cv2
import numpy as np
from PIL import Image

from .box_refine import RefineConfig, refine_rects
from .detector import DetectedRegion
from .llm_detector import OPENROUTER_ENDPOINT, _cache_dir, _cache_enabled, _retry_delay

_CACHE_VERSION = 2
GRID_MAX_SIDE = 1500
DEFAULT_ANTHROPIC_MODEL = "claude-haiku-5-5"
DEFAULT_OPENROUTER_MODEL = "anthropic/claude-haiku-5.5"

SYSTEM_PROMPT = """You find the photographic prints on scans of album and scrapbook pages.
For each print you give its four corners. Local code refines the edges afterwards, so
your job is mainly to FIND every print and give corners that are roughly right (within
about 2% of the print's size). Missing a print, or merging two prints into one box, is
far worse than a corner being a few pixels off.

The image shows the whole scan with a yellow grid. The red numbers are pixel
coordinates of this image: x is labelled along the top and bottom, y along the left and
right. Give every corner in these pixel coordinates (read them off the grid labels and
interpolate between grid lines), in the order top-left, top-right, bottom-right,
bottom-left.

Target definition (follow exactly):
- One box per photographic print, around the inner photographic image. Exclude white or
  cream print borders, scalloped edges, photo corners, tape, captions and the album page.
- Prints that touch each other (grids of small portraits, uncut sheets of
  carte-de-visite frames) are SEPARATE prints: one box per frame. Look for the thin
  lines or changes in tone between neighbouring pictures.
- Photos printed in newspaper or magazine clippings (halftone) count: box the printed
  picture, not the caption or clipping paper.
- Borderless prints: box the whole print. Rounded corners still count.
- A print seen through a cut-out mat or window, oval or rectangular: box the visible
  window opening (for an oval, the rectangle that just encloses it).
- Prints in plastic sleeves or photographed at an angle: give the real corners of the
  picture, even if the shape is a trapezoid.
- Ignore handwriting and printed text, drawings and paintings, empty sleeves or frames,
  colour targets and rulers, prints only faintly visible through another sheet, and a
  facing page that is cut off at the scan edge.
- Tissue interleaves: many albums have a thin, translucent tissue or glassine sheet
  between pages. Prints behind such a sheet look milky, hazy and low in contrast, often
  with crinkles, creases or fold lines across them and no sharp edges. They belong to
  another page: do NOT box them. Prints behind clear plastic sleeves still count.
- A print that runs off the scan edge but is mostly visible (more than about half of it
  inside the image) COUNTS: box the visible part, with the box side on the scan edge.
  Skip only small slivers of prints at the edge.

Count the prints first, then give a box for every print. If there are none, return an
empty list."""

USER_PROMPT = "Image size: {width} x {height} pixels. Find every photographic print."
CHECK_PROMPT = """This is the same image with your boxes drawn in magenta and numbered. Check them:
every print has exactly one box; no box spans two prints; no box covers something that is
not a print (text, drawing, empty frame or sleeve, a print hazy under a tissue sheet); each
box sits on the edges of the picture, not on its border or the page. Then return the full
corrected list of boxes (all of them, also the unchanged ones), in the same pixel coordinates."""

_POINT = {
    "type": "object",
    "properties": {"x": {"type": "integer"}, "y": {"type": "integer"}},
    "required": ["x", "y"],
    "additionalProperties": False,
}
SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "count": {"type": "integer"},
        "photos": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "top_left": _POINT,
                    "top_right": _POINT,
                    "bottom_right": _POINT,
                    "bottom_left": _POINT,
                },
                "required": ["top_left", "top_right", "bottom_right", "bottom_left"],
                "additionalProperties": False,
            },
        },
    },
    "required": ["count", "photos"],
    "additionalProperties": False,
}
_CORNERS = ("top_left", "top_right", "bottom_right", "bottom_left")


class HybridDetectionError(RuntimeError):
    """The vision model could not produce usable photo boxes."""


class HybridConfigurationError(HybridDetectionError):
    """No API key is configured for the chosen provider."""


@dataclass(frozen=True)
class HybridConfig:
    provider: str = ""  # "" = credentials.preferred_ai_provider()
    model: str = ""  # "" = provider default (or SCANSPLITTER_HYBRID_MODEL)
    effort: str = "medium"  # reasoning effort (Anthropic effort / OpenRouter reasoning.effort)
    max_side: int = GRID_MAX_SIDE
    check: bool = True  # second call: the model reviews its boxes drawn on the overview
    refine: RefineConfig | None = field(default_factory=RefineConfig)  # None = raw boxes
    timeout: float = 120.0
    max_retries: int = 2


# ---- grid rendering ----------------------------------------------------------------
def render_grid(img: np.ndarray, box: tuple[int, int, int, int], quads=(), max_side: int = GRID_MAX_SIDE,
                numbered: bool = False):
    """BGR crop ``box`` of ``img`` scaled to ``max_side`` with a labelled grid in original
    coordinates; ``quads`` are drawn in magenta. Shared with ``scripts/label_tool.py``."""
    x0, y0, x1, y1 = box
    sub = img[y0:y1, x0:x1]
    s = max_side / max(sub.shape[:2])
    sub = cv2.resize(sub, None, fx=s, fy=s, interpolation=cv2.INTER_AREA if s < 1 else cv2.INTER_CUBIC)
    h, w = sub.shape[:2]
    span = max(x1 - x0, y1 - y0)
    step = next((v for v in (5, 10, 20, 25, 50, 100, 200, 250, 500, 1000, 2000, 5000)
                 if span / v <= 14), 10000)
    font = cv2.FONT_HERSHEY_SIMPLEX

    def label(txt, org):
        cv2.putText(sub, txt, org, font, 0.5, (0, 0, 0), 3)
        cv2.putText(sub, txt, org, font, 0.5, (0, 0, 255), 1)

    for gx in range((x0 // step + 1) * step, x1, step):
        X = int((gx - x0) * s)
        cv2.line(sub, (X, 0), (X, h), (0, 230, 255), 1)
        label(str(gx), (X + 2, 14))
        label(str(gx), (X + 2, h - 4))
    for gy in range((y0 // step + 1) * step, y1, step):
        Y = int((gy - y0) * s)
        cv2.line(sub, (0, Y), (w, Y), (0, 230, 255), 1)
        label(str(gy), (2, Y - 3))
        label(str(gy), (w - 46, Y - 3))
    for k, q in enumerate(quads):
        pts = ((np.array(q, float) - [x0, y0]) * s).astype(int)
        cv2.polylines(sub, [pts], True, (255, 0, 255), 2 if numbered else 1)
        if numbered:
            cx, cy = pts.mean(axis=0).astype(int)
            cv2.putText(sub, str(k + 1), (int(cx) - 8, int(cy) + 8), font, 0.9, (0, 0, 0), 4)
            cv2.putText(sub, str(k + 1), (int(cx) - 8, int(cy) + 8), font, 0.9, (255, 0, 255), 2)
    return sub


def overview_png(image: Image.Image, max_side: int = GRID_MAX_SIDE,
                 quads=()) -> tuple[bytes, float, tuple[int, int]]:
    """(PNG bytes, scale shown/original, shown size). The grid is labelled in the shown
    image's own pixels: models tend to answer in the pixels they see, so labelling the
    original coordinates invited mixed-up answers on large scans."""
    scale = min(1.0, max_side / max(image.size))
    shown = (max(1, round(image.width * scale)), max(1, round(image.height * scale)))
    rgb = image.convert("RGB").resize(shown, Image.Resampling.LANCZOS) if scale < 1 else image.convert("RGB")
    bgr = cv2.cvtColor(np.asarray(rgb), cv2.COLOR_RGB2BGR)
    grid = render_grid(bgr, (0, 0, shown[0], shown[1]), quads, max(shown), numbered=bool(quads))
    ok, buf = cv2.imencode(".png", grid)
    if not ok:
        raise HybridDetectionError("could not encode the overview image")
    return buf.tobytes(), scale, shown


# ---- provider calls ----------------------------------------------------------------
NO_KEY_MESSAGE = ("AI detection needs an API key. Add an OpenRouter or Anthropic key in the "
                  "detection settings, run `scansplitter ai-key set`, or set OPENROUTER_API_KEY "
                  "or ANTHROPIC_API_KEY.")


def resolve_provider(cfg: HybridConfig) -> tuple[str, str, str]:
    """(provider, model, api_key). Keys come from the environment or the system keychain."""
    from . import credentials

    provider = cfg.provider or credentials.preferred_ai_provider()
    if not provider:
        raise HybridConfigurationError(NO_KEY_MESSAGE)
    if provider not in credentials.AI_PROVIDERS:
        raise HybridConfigurationError(f"unknown provider {provider!r}")
    key, _ = credentials.ai_key(provider)
    if not key:
        raise HybridConfigurationError(NO_KEY_MESSAGE)
    default = DEFAULT_ANTHROPIC_MODEL if provider == "anthropic" else DEFAULT_OPENROUTER_MODEL
    model = cfg.model or os.environ.get("SCANSPLITTER_HYBRID_MODEL", "").strip() or default
    return provider, model, key


def is_hybrid_configured() -> bool:
    try:
        resolve_provider(HybridConfig())
    except HybridConfigurationError:
        return False
    return True


Turn = dict[str, Any]  # {"role": "user"|"assistant", "images": [png bytes], "text": str}


def _call_anthropic(turns: list[Turn], model: str, key: str, cfg: HybridConfig) -> dict:
    import anthropic

    messages = []
    for turn in turns:
        content: list[dict[str, Any]] = [
            {"type": "image", "source": {"type": "base64", "media_type": "image/png",
                                         "data": base64.standard_b64encode(png).decode()}}
            for png in turn.get("images", ())
        ]
        content.append({"type": "text", "text": turn["text"]})
        messages.append({"role": turn["role"], "content": content})
    client = anthropic.Anthropic(api_key=key, timeout=cfg.timeout, max_retries=cfg.max_retries)
    started = time.perf_counter()
    try:
        response = client.messages.create(
            model=model,
            max_tokens=16000,
            system=SYSTEM_PROMPT,
            output_config={"effort": cfg.effort, "format": {"type": "json_schema", "schema": SCHEMA}},
            messages=messages,
        )
    except anthropic.APIStatusError as exc:
        raise HybridDetectionError(f"Anthropic request failed ({exc.status_code}): {exc.message}") from exc
    except anthropic.APIConnectionError as exc:
        raise HybridDetectionError(f"Anthropic request failed: {exc}") from exc
    if response.stop_reason == "refusal":
        raise HybridDetectionError("the model declined the request")
    if response.stop_reason == "max_tokens":
        raise HybridDetectionError("the model response was cut off")
    text = next((b.text for b in response.content if b.type == "text"), "")
    usage = response.usage
    return {
        "text": text,
        "usage": {"input_tokens": usage.input_tokens, "output_tokens": usage.output_tokens},
        "seconds": time.perf_counter() - started,
    }


def _call_openrouter(turns: list[Turn], model: str, key: str, cfg: HybridConfig) -> dict:
    messages: list[dict[str, Any]] = [{"role": "system", "content": SYSTEM_PROMPT}]
    for turn in turns:
        if turn["role"] == "assistant":
            messages.append({"role": "assistant", "content": turn["text"]})
            continue
        content: list[dict[str, Any]] = [{"type": "text", "text": turn["text"]}]
        content += [{"type": "image_url", "image_url": {"url": "data:image/png;base64," + base64.b64encode(png).decode()}}
                    for png in turn.get("images", ())]
        messages.append({"role": "user", "content": content})
    payload = {
        "model": model,
        "max_tokens": 16000,
        "reasoning": {"effort": cfg.effort},
        "messages": messages,
        "response_format": {"type": "json_schema",
                            "json_schema": {"name": "photo_boxes", "strict": True, "schema": SCHEMA}},
    }
    request = urllib.request.Request(
        OPENROUTER_ENDPOINT,
        data=json.dumps(payload).encode(),
        headers={"Authorization": f"Bearer {key}", "Content-Type": "application/json",
                 "X-Title": "ScanSplitter LLM hybrid detector"},
        method="POST",
    )
    started = time.perf_counter()
    for attempt in range(cfg.max_retries + 1):
        try:
            with urllib.request.urlopen(request, timeout=cfg.timeout) as resp:
                result = json.loads(resp.read())
            break
        except urllib.error.HTTPError as exc:
            if (exc.code in (408, 409, 429) or exc.code >= 500) and attempt < cfg.max_retries:
                time.sleep(_retry_delay(attempt, exc.headers.get("Retry-After") if exc.headers else None))
                continue
            raise HybridDetectionError(f"OpenRouter request failed ({exc.code})") from exc
        except (urllib.error.URLError, TimeoutError) as exc:
            if attempt < cfg.max_retries:
                time.sleep(_retry_delay(attempt, None))
                continue
            raise HybridDetectionError(f"OpenRouter request failed: {exc}") from exc
    try:
        content = result["choices"][0]["message"]["content"]
        if isinstance(content, list):
            content = "".join(p.get("text", "") for p in content if isinstance(p, dict))
    except (KeyError, IndexError, TypeError) as exc:
        raise HybridDetectionError("OpenRouter returned no message") from exc
    usage = result.get("usage") or {}
    return {
        "text": content,
        "usage": {"input_tokens": usage.get("prompt_tokens"), "output_tokens": usage.get("completion_tokens"),
                  "cost": usage.get("cost")},
        "seconds": time.perf_counter() - started,
    }


def parse_quads(text: str, size: tuple[int, int]) -> list[list[list[float]]]:
    try:
        data = json.loads(text)
        photos = data["photos"]
    except (json.JSONDecodeError, KeyError, TypeError) as exc:
        raise HybridDetectionError("the model returned invalid JSON") from exc
    width, height = size
    quads = []
    for photo in photos if isinstance(photos, list) else []:
        try:
            quad = [[float(photo[c]["x"]), float(photo[c]["y"])] for c in _CORNERS]
        except (KeyError, TypeError, ValueError):
            continue
        arr = np.clip(np.asarray(quad, dtype=np.float32), 0, [width, height]).astype(np.float32)
        if cv2.contourArea(cv2.convexHull(arr)) < 16.0:
            continue
        quads.append(arr.tolist())
    return quads


# ---- cache --------------------------------------------------------------------------
def _cache_key(png: bytes, provider: str, model: str, cfg: HybridConfig, check_of: str = "") -> str:
    request: dict[str, Any] = {"v": _CACHE_VERSION, "kind": "hybrid", "provider": provider, "model": model,
                               "effort": cfg.effort, "system": SYSTEM_PROMPT, "user": USER_PROMPT,
                               "schema": SCHEMA}
    if check_of:  # the check call also depends on the first answer
        request["check"] = [CHECK_PROMPT, check_of]
    identity = json.dumps(request, sort_keys=True).encode()
    return hashlib.sha256(identity + b"\0" + png).hexdigest()


def _cache_read(key: str) -> dict | None:
    try:
        value = json.loads((_cache_dir() / f"hybrid-{key}.json").read_text())
    except (OSError, json.JSONDecodeError):
        return None
    return value if isinstance(value, dict) and value.get("v") == _CACHE_VERSION else None


def _cache_write(key: str, value: dict) -> None:
    directory = _cache_dir()
    tmp = directory / f".hybrid-{key}.{uuid.uuid4().hex}.tmp"
    try:
        directory.mkdir(parents=True, exist_ok=True)
        tmp.write_text(json.dumps({**value, "v": _CACHE_VERSION}))
        os.replace(tmp, directory / f"hybrid-{key}.json")
    except OSError:
        tmp.unlink(missing_ok=True)


# ---- public API ----------------------------------------------------------------------
def _cached_call(key: str, cache_on: bool, call, turns, model, api_key, cfg, validate) -> dict:
    hit = _cache_read(key) if cache_on else None
    if hit is not None:
        validate(hit["text"])
        return {**hit, "cached": True}
    result = call(turns, model, api_key, cfg)
    validate(result["text"])  # never cache an unusable answer
    if cache_on:
        _cache_write(key, result)
    return {**result, "cached": False}


def ask_model(image: Image.Image, cfg: HybridConfig | None = None, use_cache: bool | None = None) -> dict:
    """One vision call (two with ``cfg.check``).

    Returns {"quads", "first_quads", "usage", "seconds", "cached", "provider", "model"};
    quads are in original pixel coordinates."""
    cfg = cfg or HybridConfig()
    provider, model, api_key = resolve_provider(cfg)
    png, scale, shown = overview_png(image, cfg.max_side)

    def shown_quads(text: str) -> list:
        return parse_quads(text, shown)

    def to_original(quads: list) -> list:
        return [[[x / scale, y / scale] for x, y in q] for q in quads]

    cache_on = _cache_enabled() if use_cache is None else use_cache
    call = _call_anthropic if provider == "anthropic" else _call_openrouter
    turns: list[Turn] = [{"role": "user", "images": [png],
                          "text": USER_PROMPT.format(width=shown[0], height=shown[1])}]
    first = _cached_call(_cache_key(png, provider, model, cfg), cache_on, call, turns, model, api_key, cfg,
                         shown_quads)
    first_quads = shown_quads(first["text"])
    out = {"usage": dict(first.get("usage") or {}), "seconds": first.get("seconds") or 0.0,
           "cached": first["cached"], "provider": provider, "model": model,
           "first_quads": to_original(first_quads), "quads": to_original(first_quads)}
    if not cfg.check:
        return out
    overlay, _, _ = overview_png(image, cfg.max_side, first_quads)
    turns += [{"role": "assistant", "text": first["text"]},
              {"role": "user", "images": [overlay], "text": CHECK_PROMPT}]
    second = _cached_call(_cache_key(png, provider, model, cfg, first["text"]), cache_on, call, turns, model,
                          api_key, cfg, shown_quads)
    for k, v in (second.get("usage") or {}).items():
        if v is not None:
            out["usage"][k] = (out["usage"].get(k) or 0) + v
    out["seconds"] += second.get("seconds") or 0.0
    out["cached"] = out["cached"] and second["cached"]
    out["quads"] = to_original(shown_quads(second["text"]))
    return out


def _region(rect, image_size: tuple[int, int]) -> DetectedRegion:
    (cx, cy), (w, h), angle = rect
    width, height = image_size
    x, y, bw, bh = cv2.boundingRect(cv2.boxPoints(rect).astype(np.float32))
    x0, y0 = max(0, x), max(0, y)
    return DetectedRegion(center=(float(cx), float(cy)), size=(float(w), float(h)), angle=float(angle),
                          area=float(w * h), area_ratio=float(w * h) / (width * height),
                          x=x0, y=y0, width=min(width - x0, bw), height=min(height - y0, bh))


def detect_photos_llm_hybrid(
    image: Image.Image,
    min_area_ratio: float = 0.0,
    max_area_ratio: float = 1.0,
    *,
    provider: str = "",
    model: str = "",
    effort: str = "medium",
    check: bool = True,
    refine: bool = True,
) -> list[DetectedRegion]:
    """Vision-model boxes refined locally. Area limits default to off: the model decides."""
    cfg = HybridConfig(provider=provider, model=model, effort=effort, check=check,
                       refine=RefineConfig() if refine else None)
    quads = ask_model(image, cfg)["quads"]
    rects = [cv2.minAreaRect(np.asarray(q, dtype=np.float32)) for q in quads]
    if cfg.refine is not None and rects:
        rects = refine_rects(image, rects, cfg.refine)
    regions = [_region(r, image.size) for r in rects]
    regions = [r for r in regions if min_area_ratio <= r.area_ratio <= max_area_ratio]
    row = max(1, round(image.size[1] * 0.05))
    return sorted(regions, key=lambda r: (r.y // row, r.x))
