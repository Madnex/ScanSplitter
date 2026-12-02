import json

import numpy as np
import pytest
from PIL import Image, ImageDraw

from scansplitter import llm_hybrid as lh
from scansplitter.detection import detect_regions


def _page():
    image = Image.new("RGB", (1200, 900), (235, 230, 220))
    draw = ImageDraw.Draw(image)
    draw.rectangle((100, 100, 499, 399), fill=(40, 60, 90))
    draw.rectangle((650, 450, 1049, 799), fill=(90, 50, 40))
    return image


def _answer(quads):
    names = ("top_left", "top_right", "bottom_right", "bottom_left")
    photos = [{n: {"x": x, "y": y} for n, (x, y) in zip(names, q, strict=True)} for q in quads]
    return json.dumps({"count": len(photos), "photos": photos})


def test_parse_quads_clips_and_skips_degenerate():
    text = _answer([[[-5, 10], [300, 10], [300, 200], [-5, 200]], [[5, 5], [6, 5], [6, 6], [5, 6]]])
    quads = lh.parse_quads(text, (1000, 800))
    assert quads == [[[0.0, 10.0], [300.0, 10.0], [300.0, 200.0], [0.0, 200.0]]]


def test_parse_quads_rejects_invalid_json():
    with pytest.raises(lh.HybridDetectionError):
        lh.parse_quads("not json", (10, 10))


def test_overview_png_has_grid_size():
    import cv2

    png = lh.overview_png(_page(), max_side=600)
    img = cv2.imdecode(np.frombuffer(png, np.uint8), cv2.IMREAD_COLOR)
    assert max(img.shape[:2]) == 600


def test_provider_resolution(monkeypatch):
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    monkeypatch.delenv("OPENROUTER_API_KEY", raising=False)
    monkeypatch.delenv("SCANSPLITTER_HYBRID_PROVIDER", raising=False)
    monkeypatch.delenv("SCANSPLITTER_HYBRID_MODEL", raising=False)
    assert not lh.is_hybrid_configured()
    monkeypatch.setenv("OPENROUTER_API_KEY", "k")
    assert lh.resolve_provider(lh.HybridConfig())[:2] == ("openrouter", lh.DEFAULT_OPENROUTER_MODEL)
    monkeypatch.setenv("ANTHROPIC_API_KEY", "k")
    assert lh.resolve_provider(lh.HybridConfig())[:2] == ("anthropic", lh.DEFAULT_ANTHROPIC_MODEL)


def test_detect_refines_rough_boxes_and_caches(monkeypatch, tmp_path):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "k")
    monkeypatch.setenv("SCANSPLITTER_LLM_CACHE_DIR", str(tmp_path))
    monkeypatch.delenv("SCANSPLITTER_HYBRID_PROVIDER", raising=False)
    calls = []

    def fake_call(png, size, model, key, cfg):
        calls.append(model)
        # rough boxes, each side 8-15 px off the true print edge
        text = _answer([[[92, 110], [510, 110], [510, 390], [92, 390]],
                        [[660, 440], [1040, 440], [1040, 810], [660, 810]]])
        return {"text": text, "usage": {"input_tokens": 1, "output_tokens": 1}, "seconds": 0.0}

    monkeypatch.setattr(lh, "_call_anthropic", fake_call)
    image = _page()
    regions = detect_regions(image, "llm-hybrid", 0.02, 0.8)
    assert len(regions) == 2
    first = regions[0]
    w, h = sorted(first.size, reverse=True)
    assert abs(first.center[0] - 300) < 4 and abs(first.center[1] - 250) < 4
    assert abs(w - 400) < 8 and abs(h - 300) < 8
    lh.detect_photos_llm_hybrid(image)
    assert len(calls) == 1  # second run served from the cache
