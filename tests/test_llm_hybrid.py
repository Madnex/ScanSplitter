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

    png, scale, shown = lh.overview_png(_page(), max_side=600)
    img = cv2.imdecode(np.frombuffer(png, np.uint8), cv2.IMREAD_COLOR)
    assert img.shape[:2] == (450, 600) and shown == (600, 450) and scale == 0.5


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
    """The model answers in the shown image's pixels; boxes come back in original pixels."""
    monkeypatch.setenv("ANTHROPIC_API_KEY", "k")
    monkeypatch.setenv("SCANSPLITTER_LLM_CACHE_DIR", str(tmp_path))
    monkeypatch.delenv("SCANSPLITTER_HYBRID_PROVIDER", raising=False)
    calls = []

    def fake_call(turns, model, key, cfg):
        calls.append(model)
        assert "1200 x 900" in turns[0]["text"]  # below max_side: shown at full size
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
    assert len(calls) == 2  # first answer + check call (the fake confirms the same boxes)
    lh.detect_photos_llm_hybrid(image)
    assert len(calls) == 2  # second run served from the cache


def test_large_scan_answers_are_scaled_back(monkeypatch, tmp_path):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "k")
    monkeypatch.setenv("SCANSPLITTER_LLM_CACHE_DIR", str(tmp_path))
    monkeypatch.delenv("SCANSPLITTER_HYBRID_PROVIDER", raising=False)

    def fake_call(turns, model, key, cfg):
        assert "1500 x 1125" in turns[0]["text"]
        return {"text": _answer([[[150, 150], [600, 150], [600, 450], [150, 450]]]), "seconds": 0.0}

    monkeypatch.setattr(lh, "_call_anthropic", fake_call)
    quads = lh.ask_model(Image.new("RGB", (3000, 2250)), lh.HybridConfig())["quads"]
    assert quads == [[[300.0, 300.0], [1200.0, 300.0], [1200.0, 900.0], [300.0, 900.0]]]


def test_check_pass_replaces_first_answer(monkeypatch, tmp_path):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "k")
    monkeypatch.setenv("SCANSPLITTER_LLM_CACHE_DIR", str(tmp_path))
    monkeypatch.delenv("SCANSPLITTER_HYBRID_PROVIDER", raising=False)
    first = _answer([[[10, 10], [50, 10], [50, 50], [10, 50]], [[60, 60], [90, 60], [90, 90], [60, 90]]])
    second = _answer([[[12, 12], [50, 12], [50, 50], [12, 50]]])
    seen = []

    def fake_call(turns, model, key, cfg):
        seen.append([t["role"] for t in turns])
        text = first if len(turns) == 1 else second
        return {"text": text, "usage": {"input_tokens": 10, "output_tokens": 2}, "seconds": 1.0}

    monkeypatch.setattr(lh, "_call_anthropic", fake_call)
    image = Image.new("RGB", (100, 100))
    out = lh.ask_model(image, lh.HybridConfig(check=True))
    assert seen == [["user"], ["user", "assistant", "user"]]
    assert len(out["first_quads"]) == 2 and len(out["quads"]) == 1
    assert out["usage"] == {"input_tokens": 20, "output_tokens": 4}
    # the first answer is shared with the single-call mode through the cache
    assert len(lh.ask_model(image, lh.HybridConfig(check=False))["quads"]) == 2 and len(seen) == 2


def test_keychain_key_is_used_and_env_wins(memory_keyring, monkeypatch):
    from scansplitter import credentials

    assert credentials.preferred_ai_provider() is None
    credentials.save_ai_key("openrouter", "sk-or-stored")
    assert lh.resolve_provider(lh.HybridConfig()) == ("openrouter", lh.DEFAULT_OPENROUTER_MODEL, "sk-or-stored")
    monkeypatch.setenv("OPENROUTER_API_KEY", "sk-or-env")
    assert credentials.ai_key("openrouter") == ("sk-or-env", "env")
    credentials.save_ai_key("anthropic", "sk-ant-stored")
    assert lh.resolve_provider(lh.HybridConfig())[0] == "anthropic"  # saved last = preferred
    assert credentials.delete_ai_key("anthropic") is True
    assert lh.resolve_provider(lh.HybridConfig())[0] == "openrouter"


def test_ai_key_endpoints_never_return_the_key(monkeypatch):
    from fastapi.testclient import TestClient

    from scansplitter.api import app

    client = TestClient(app)
    assert client.get("/api/ai/status").json()["configured"] is False
    res = client.put("/api/ai/key", json={"provider": "openrouter", "api_key": "sk-or-secret"})
    assert res.status_code == 200 and "sk-or-secret" not in res.text
    body = res.json()
    assert body["configured"] and body["active_provider"] == "openrouter"
    assert body["providers"]["openrouter"]["source"] == "keychain"
    assert client.put("/api/ai/key", json={"provider": "x", "api_key": "k"}).status_code == 422
    assert client.delete("/api/ai/key/openrouter").json()["configured"] is False
    monkeypatch.setenv("SCANSPLITTER_LOCAL_MODE", "0")
    assert client.put("/api/ai/key", json={"provider": "openrouter", "api_key": "k"}).status_code == 403
