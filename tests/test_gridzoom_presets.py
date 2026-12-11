"""Grid+zoom model presets, price estimates and how a preset reaches the model. No network."""

import io
import json
import time

import pytest
from fastapi.testclient import TestClient
from PIL import Image

from scansplitter import cloud_usage, gridzoom, gridzoom_presets, llm_detector
from scansplitter.api import app
from scansplitter.datasets import prelabel
from scansplitter.datasets.catalog import CatalogError

client = TestClient(app)
_REAL_FETCH = gridzoom_presets._fetch_models  # conftest stubs the module attribute

QUAD = [[400, 300], [1400, 300], [1400, 1100], [400, 1100]]
OPUS, SONNET, HAIKU = (gridzoom_presets.OPUS, gridzoom_presets.SONNET, gridzoom_presets.HAIKU)


@pytest.fixture
def env(monkeypatch, tmp_path):
    monkeypatch.setenv("SCANSPLITTER_LLM_CACHE_DIR", str(tmp_path / "cache"))
    monkeypatch.setenv("OPENROUTER_API_KEY", "key")
    monkeypatch.setenv("SCANSPLITTER_DATA_DIR", str(tmp_path / "data"))
    for name in ("SCANSPLITTER_GRIDZOOM_MODEL", "SCANSPLITTER_GRIDZOOM_REFINE_MODEL",
                 "SCANSPLITTER_GRIDZOOM_COST_PER_IMAGE"):
        monkeypatch.delenv(name, raising=False)


class _Response:
    def __init__(self, body):
        self.body = json.dumps(body).encode()

    def __enter__(self):
        return self

    def __exit__(self, *_a):
        return None

    def read(self):
        return self.body


def _install(monkeypatch, models_seen):
    """Fake OpenRouter: records the model of every call."""
    def fake(request, timeout):
        payload = json.loads(request.data)
        models_seen.append(payload["model"])
        text = payload["messages"][0]["content"][0]["text"]
        content = ({"prints": [{"corners": QUAD}]} if text == gridzoom.OVERVIEW_PROMPT
                   else {"crops": [{"index": 0, "corners": QUAD}]})
        return _Response({"choices": [{"message": {"content": json.dumps(content)}}],
                          "usage": {"prompt_tokens": 10, "completion_tokens": 2, "cost": 0.01}})

    monkeypatch.setattr(llm_detector.urllib.request, "urlopen", fake)


def _png() -> bytes:
    buffer = io.BytesIO()
    Image.new("RGB", (1200, 800), "white").save(buffer, format="PNG")
    return buffer.getvalue()


def _wait(job_id):
    deadline = time.monotonic() + 20
    while time.monotonic() < deadline:
        job = client.get(f"/api/jobs/{job_id}").json()
        if job["status"] in {"succeeded", "failed", "cancelled"}:
            return job
        time.sleep(0.02)
    pytest.fail("job did not finish")


# --- presets and the allowlist ------------------------------------------------------


def test_default_presets_and_models(env):
    ids = [p.id for p in gridzoom_presets.list_presets()]
    assert ids == ["opus", "sonnet", "haiku", "haiku-opus"]
    assert gridzoom_presets.default_preset_id() == "opus"
    mixed = gridzoom_presets.resolve_preset("haiku-opus")
    assert (mixed.overview, mixed.refine) == (HAIKU, OPUS)
    assert mixed.label == "Haiku finds, Opus refines"
    assert gridzoom_presets.resolve_preset(None).id == "opus"
    assert gridzoom.gridzoom_model() == gridzoom.gridzoom_refine_model() == OPUS


def test_env_models_matching_a_preset_select_it(env, monkeypatch):
    monkeypatch.setenv("SCANSPLITTER_GRIDZOOM_MODEL", HAIKU)
    monkeypatch.setenv("SCANSPLITTER_GRIDZOOM_REFINE_MODEL", OPUS)
    assert gridzoom_presets.default_preset_id() == "haiku-opus"
    assert [p.id for p in gridzoom_presets.list_presets()] == ["opus", "sonnet", "haiku", "haiku-opus"]


def test_unmatched_env_models_become_the_custom_default(env, monkeypatch):
    monkeypatch.setenv("SCANSPLITTER_GRIDZOOM_MODEL", "x/finder")
    monkeypatch.setenv("SCANSPLITTER_GRIDZOOM_REFINE_MODEL", "x/fixer")
    presets = gridzoom_presets.list_presets()
    assert presets[-1].id == "custom" and presets[-1].label == "Server default"
    assert gridzoom_presets.default_preset_id() == "custom"
    assert (gridzoom.gridzoom_model(), gridzoom.gridzoom_refine_model()) == ("x/finder", "x/fixer")
    # only the overview variable set: refine follows it
    monkeypatch.delenv("SCANSPLITTER_GRIDZOOM_REFINE_MODEL")
    assert gridzoom.gridzoom_refine_model() == "x/finder"


def test_unknown_presets_are_rejected(env):
    for bad in ("gpt", "custom", "anthropic/claude-opus-5.5", " opus"):
        with pytest.raises(gridzoom_presets.GridZoomPresetError):
            gridzoom_presets.resolve_preset(bad)
    with pytest.raises(gridzoom_presets.GridZoomPresetError):
        gridzoom.options_for_preset("nope")


# --- price estimates ------------------------------------------------------------------


def _live(prices, calls=None):
    def fetch():
        if calls is not None:
            calls.append(1)
        return {k: v for k, v in prices.items()}
    return fetch


def test_estimate_uses_fallback_table_when_fetch_fails(env):
    # conftest makes the fetch fail
    estimates = {p.id: gridzoom_presets.estimate_cost_usd(p) for p in gridzoom_presets.PRESETS}
    assert estimates["opus"] == pytest.approx(0.09, abs=0.002)
    assert estimates["sonnet"] == pytest.approx(estimates["opus"] / 2, abs=0.001)
    assert estimates["haiku"] < 0.005
    assert estimates["haiku"] < estimates["haiku-opus"] < estimates["opus"]
    assert gridzoom_presets.pricing_is_live() is False


def test_estimate_uses_live_prices_and_caches_them(env, monkeypatch):
    calls: list[int] = []
    monkeypatch.setattr(gridzoom_presets, "_fetch_models", _live(
        {OPUS: (1e-5, 1e-4), HAIKU: (0.0, 0.0)}, calls))
    opus = gridzoom_presets.resolve_preset("opus")
    # 5000*1e-5 + 800*1e-4 + 11000*1e-5 + 500*1e-4 = 0.05+0.08+0.11+0.05
    assert gridzoom_presets.estimate_cost_usd(opus) == pytest.approx(0.29)
    assert gridzoom_presets.estimate_cost_usd(gridzoom_presets.resolve_preset("haiku")) == 0.0
    # unlisted model keeps its static price
    assert gridzoom_presets.estimate_cost_usd(gridzoom_presets.resolve_preset("sonnet")) > 0
    assert len(calls) == 1 and gridzoom_presets.pricing_is_live() is True


def test_parse_models_listing(env, monkeypatch):
    body = {"data": [
        {"id": "a/b", "pricing": {"prompt": "0.000001", "completion": "0.000004"}},
        {"id": "bad", "pricing": {"prompt": "free", "completion": "1"}}, {"id": "none"}]}
    asked = []

    def fake_urlopen(request, timeout):
        asked.append((request.full_url, timeout))
        return _Response(body)

    monkeypatch.setattr(gridzoom_presets.urllib.request, "urlopen", fake_urlopen)
    assert _REAL_FETCH() == {"a/b": (1e-6, 4e-6)}
    assert asked == [("https://openrouter.ai/api/v1/models", gridzoom_presets.PRICING_TIMEOUT_SECONDS)]


def test_cost_override_applies_to_the_default_preset_only(env, monkeypatch):
    monkeypatch.setenv("SCANSPLITTER_GRIDZOOM_COST_PER_IMAGE", "0.07")
    estimates = {p["id"]: p["estimated_cost_per_page_usd"] for p in gridzoom_presets.describe_presets()}
    assert estimates["opus"] == 0.07  # opus is the default here
    assert estimates["sonnet"] != 0.07 and estimates["haiku"] != 0.07
    monkeypatch.setenv("SCANSPLITTER_GRIDZOOM_MODEL", "x/finder")
    estimates = {p["id"]: p["estimated_cost_per_page_usd"] for p in gridzoom_presets.describe_presets()}
    assert estimates["custom"] == 0.07 and estimates["opus"] != 0.07
    monkeypatch.setenv("SCANSPLITTER_GRIDZOOM_COST_PER_IMAGE", "not-a-number")
    assert gridzoom_presets.cost_override() is None


def test_capabilities_payload_lists_presets(env):
    data = client.get("/api/capabilities").json()["cloud_detectors"]["gridzoom"]
    assert data["default_preset"] == "opus"
    assert data["models"] == {"overview": OPUS, "refine": OPUS}
    presets = {p["id"]: p for p in data["presets"]}
    assert list(presets) == ["opus", "sonnet", "haiku", "haiku-opus"]
    assert presets["haiku-opus"]["models"] == {"overview": HAIKU, "refine": OPUS}
    assert presets["opus"]["label"] == "Opus 5.5 (most accurate)"
    assert all(p["estimated_cost_per_page_usd"] > 0 for p in presets.values())
    assert data["estimated_cost_per_page_usd"] == presets["opus"]["estimated_cost_per_page_usd"]
    assert cloud_usage.describe()["gridzoom"]["default_preset"] == "opus"


# --- preset reaches the model: Quick detect ---------------------------------------------


def test_detect_preset_selects_models_and_cache_is_per_model(env, monkeypatch):
    seen: list[str] = []
    _install(monkeypatch, seen)
    session = client.post("/api/upload", files={"file": ("a.png", _png(), "image/png")}).json()
    body = {"session_id": session["session_id"], "detection_mode": "gridzoom"}

    first = client.post("/api/detect", json={**body, "gridzoom_preset": "haiku-opus"})
    assert first.status_code == 200
    assert seen == [HAIKU, OPUS]
    assert first.json()["cloud"]["models"] == {"overview": HAIKU, "refine": OPUS}

    # another preset must not be served from haiku-opus' cache
    seen.clear()
    second = client.post("/api/detect", json={**body, "gridzoom_preset": "sonnet"})
    assert seen == [SONNET, SONNET] and second.json()["cloud"]["cached"] is False

    # the same preset again is a cache hit
    seen.clear()
    again = client.post("/api/detect", json={**body, "gridzoom_preset": "haiku-opus"})
    assert seen == [] and again.json()["cloud"]["cached"] is True

    # no preset: server default (opus). Its refine call is byte-identical to the one haiku-opus
    # already paid for (same model, same crop), so only the overview goes out.
    client.post("/api/detect", json=body)
    assert seen == [OPUS]


def test_detect_unknown_preset_is_400_and_calls_nothing(env, monkeypatch):
    seen: list[str] = []
    _install(monkeypatch, seen)
    session = client.post("/api/upload", files={"file": ("a.png", _png(), "image/png")}).json()
    for bad in ("evil/model", ""):
        response = client.post("/api/detect", json={
            "session_id": session["session_id"], "detection_mode": "gridzoom",
            "gridzoom_preset": bad})
        assert response.status_code == 400
    assert seen == []


# --- project settings -----------------------------------------------------------------------


def test_project_preset_is_validated_persisted_and_used(env, monkeypatch):
    seen: list[str] = []
    _install(monkeypatch, seen)
    pid = client.post("/api/projects", json={"name": "Presets"}).json()["id"]
    assert client.get(f"/api/projects/{pid}").json()["settings"]["gridzoom_preset"] is None
    for bad in ("nope", "", 3):
        response = client.patch(f"/api/projects/{pid}", json={"settings": {"gridzoom_preset": bad}})
        assert response.status_code == 400, bad
    ok = client.patch(f"/api/projects/{pid}", json={"settings": {
        "detection_mode": "gridzoom", "gridzoom_preset": "haiku"}})
    assert ok.status_code == 200 and ok.json()["settings"]["gridzoom_preset"] == "haiku"
    upload = client.post(f"/api/projects/{pid}/scans?detect=false",
                         files=[("files", ("a.png", _png(), "image/png"))])
    sid = upload.json()["scans"][0]["id"]
    job = _wait(client.post(f"/api/projects/{pid}/scans/{sid}/detect").json()["job_id"])
    assert job["status"] == "succeeded", job
    assert seen == [HAIKU, HAIKU]
    scan = client.get(f"/api/projects/{pid}").json()["scans"][0]
    assert scan["detection_usage"]["models"] == {"overview": HAIKU, "refine": HAIKU}
    # clearing returns to the server default
    client.patch(f"/api/projects/{pid}", json={"settings": {"gridzoom_preset": None}})
    seen.clear()
    _wait(client.post(f"/api/projects/{pid}/scans/{sid}/detect").json()["job_id"])
    assert seen == [OPUS, OPUS]


# --- dataset pre-labeling -----------------------------------------------------------------------


@pytest.fixture
def catalog(env, monkeypatch):
    from scansplitter.datasets import catalog as cat

    monkeypatch.setenv("SCANSPLITTER_DATASETS", "1")
    cat._catalogs.clear()
    catalog = cat.get_catalog()
    path = catalog.root / "items" / "1.png"
    path.parent.mkdir(parents=True, exist_ok=True)
    Image.new("RGB", (1200, 800), (200, 200, 200)).save(path)
    catalog.add_item({"id": "a" * 64, "file": "items/1.png", "width": 1200, "height": 800,
                      "source": "pool:test", "privacy": "public", "group": "g"})
    catalog.add_item({"id": "b" * 64, "file": "items/1.png", "width": 1200, "height": 800,
                      "source": "pool:test", "privacy": "private", "group": "g"})
    return catalog


def test_prelabel_plan_prices_the_chosen_preset(catalog):
    plan = prelabel.vlm_plan(catalog, ["a" * 64], False, ("gridzoom",), "haiku")
    assert plan["model"] == HAIKU
    assert plan["cost_per_image_usd"] < 0.01
    mixed = prelabel.vlm_plan(catalog, ["a" * 64], False, ("gridzoom",), "haiku-opus")
    assert mixed["model"] == f"{HAIKU}+{OPUS}"
    default = prelabel.vlm_plan(catalog, ["a" * 64], False, ("gridzoom",))
    assert default["model"] == OPUS and default["cost_per_image_usd"] == pytest.approx(0.09, abs=0.002)
    with pytest.raises(CatalogError):
        prelabel.vlm_plan(catalog, ["a" * 64], False, ("gridzoom",), "bogus")


def test_prelabel_run_uses_the_preset_and_keeps_the_privacy_gate(catalog, monkeypatch):
    seen: list[str] = []
    _install(monkeypatch, seen)
    result = prelabel.run_prelabel(catalog, ["a" * 64, "b" * 64], ["gridzoom"], False, 1,
                                   lambda *_: None, lambda: False, "sonnet")
    assert result["processed"] == 1 and result["vlm_skipped_private"] == 1
    assert seen == [SONNET, SONNET]  # the private item never reached the API
    layer = catalog.get_item("a" * 64)["prelabels"]["gridzoom"]
    assert layer["model"] == f"{SONNET}" and layer["usage"]["models"]["overview"] == SONNET
    with pytest.raises(CatalogError):
        prelabel.run_prelabel(catalog, ["a" * 64], ["gridzoom"], False, 1,
                              lambda *_: None, lambda: False, "bogus")
    with pytest.raises(prelabel.PrivacyError):
        prelabel.prelabel_item(catalog, "b" * 64, ["gridzoom"], False, "sonnet")


def test_prelabel_api_validates_the_preset(catalog, monkeypatch):
    seen: list[str] = []
    _install(monkeypatch, seen)
    body = {"ids": ["a" * 64], "detectors": ["gridzoom"]}
    assert client.post("/api/datasets/prelabel/plan",
                       json={**body, "gridzoom_preset": "bogus"}).status_code == 400
    plan = client.post("/api/datasets/prelabel/plan",
                       json={**body, "gridzoom_preset": "haiku-opus"}).json()["vlm"]
    assert plan["model"] == f"{HAIKU}+{OPUS}"
    assert client.post("/api/datasets/prelabel",
                       json={**body, "gridzoom_preset": "bogus"}).status_code == 400
    job = client.post("/api/datasets/prelabel", json={
        **body, "gridzoom_preset": "haiku", "confirm_vlm_count": 1}).json()["job_id"]
    assert _wait(job)["status"] == "succeeded"
    assert seen == [HAIKU, HAIKU]
