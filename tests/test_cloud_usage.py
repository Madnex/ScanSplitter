"""Model and cost transparency for the cloud detectors. All HTTP is mocked."""

import io
import json
import time

import pytest
from fastapi.testclient import TestClient
from PIL import Image

from scansplitter import cloud_usage, gridzoom, llm_detector
from scansplitter.api import app

client = TestClient(app)

QUAD = [[400, 300], [1400, 300], [1400, 1100], [400, 1100]]


class _Response:
    def __init__(self, body):
        self.body = json.dumps(body).encode()

    def __enter__(self):
        return self

    def __exit__(self, *_a):
        return None

    def read(self):
        return self.body


def _body(content, usage):
    body = {"choices": [{"message": {"content": json.dumps(content)}}]}
    if usage is not None:
        body["usage"] = usage
    return body


@pytest.fixture
def env(monkeypatch, tmp_path):
    monkeypatch.setenv("SCANSPLITTER_LLM_CACHE_DIR", str(tmp_path / "cache"))
    monkeypatch.setenv("OPENROUTER_API_KEY", "key")
    monkeypatch.setenv("OPENROUTER_MODEL", "x/one-shot")
    monkeypatch.setenv("SCANSPLITTER_GRIDZOOM_MODEL", "x/finder")
    monkeypatch.setenv("SCANSPLITTER_GRIDZOOM_REFINE_MODEL", "x/fixer")
    monkeypatch.setenv("SCANSPLITTER_DATA_DIR", str(tmp_path / "data"))


def _install(monkeypatch, usage, requests=None):
    """Route both detectors; ``usage`` is the usage block (or None) of every response."""
    def fake(request, timeout):
        payload = json.loads(request.data)
        if requests is not None:
            requests.append(payload)
        text = payload["messages"][0]["content"][0]["text"]
        if text == gridzoom.OVERVIEW_PROMPT:
            return _Response(_body({"prints": [{"corners": QUAD}]}, usage))
        if text == gridzoom.REFINE_PROMPT:
            return _Response(_body({"crops": [{"index": 0, "corners": QUAD}]}, usage))
        corners = [{"x": 100, "y": 100}, {"x": 600, "y": 100},
                   {"x": 600, "y": 600}, {"x": 100, "y": 600}]
        return _Response(_body({"photos": [{"corners": corners}]}, usage))

    monkeypatch.setattr(llm_detector.urllib.request, "urlopen", fake)


def _page():
    return Image.new("RGB", (3000, 2000), "white")


def test_requests_ask_for_usage_accounting(env, monkeypatch):
    seen = []
    _install(monkeypatch, {"cost": 0.01}, seen)
    gridzoom.run_gridzoom(_page(), gridzoom.GridZoomOptions())
    llm_detector.detect_photos_openrouter(_page())
    assert seen and all(p["usage"] == {"include": True} for p in seen)


def test_gridzoom_sums_cost_tokens_and_requests(env, monkeypatch):
    _install(monkeypatch, {"prompt_tokens": 100, "completion_tokens": 10, "cost": 0.02})
    gridzoom.detect_photos_gridzoom(_page())
    info = cloud_usage.collect("gridzoom")
    assert info["detector"] == "gridzoom"
    assert info["models"] == {"overview": "x/finder", "refine": "x/fixer"}
    assert info["requests"] == 2 and info["cost_usd"] == pytest.approx(0.04)
    assert info["tokens"] == {"prompt": 200, "completion": 20} and info["cached"] is False
    assert cloud_usage.collect("gridzoom") is None  # consumed once


def test_missing_cost_is_reported_as_unknown(env, monkeypatch):
    _install(monkeypatch, None)
    gridzoom.detect_photos_gridzoom(_page())
    assert cloud_usage.collect("gridzoom")["cost_usd"] is None
    llm_detector.detect_photos_openrouter(_page())
    info = cloud_usage.collect("openrouter")
    assert info["cost_usd"] is None and info["requests"] == 1 and info["cached"] is False


def test_cache_hit_costs_nothing_but_keeps_original_tokens(env, monkeypatch):
    _install(monkeypatch, {"prompt_tokens": 50, "completion_tokens": 5, "cost": 0.03})
    llm_detector.detect_photos_openrouter(_page())
    first = cloud_usage.collect("openrouter")
    assert first["cost_usd"] == pytest.approx(0.03) and not first["cached"]
    llm_detector.detect_photos_openrouter(_page())
    second = cloud_usage.collect("openrouter")
    assert second["cost_usd"] == 0.0 and second["cached"] and second["requests"] == 0
    assert second["tokens"]["prompt"] == 50

    gridzoom.detect_photos_gridzoom(_page())
    cloud_usage.collect("gridzoom")
    gridzoom.detect_photos_gridzoom(_page())
    again = cloud_usage.collect("gridzoom")
    assert again["cost_usd"] == 0.0 and again["cached"] and again["requests"] == 0
    assert again["cached_requests"] == 2


def test_capabilities_list_models_and_estimates(env, monkeypatch):
    monkeypatch.setenv("SCANSPLITTER_GRIDZOOM_COST_PER_IMAGE", "0.07")
    data = client.get("/api/capabilities").json()
    assert data["openrouter_configured"] is True
    detectors = data["cloud_detectors"]
    assert detectors["gridzoom"]["models"] == {"overview": "x/finder", "refine": "x/fixer"}
    assert detectors["gridzoom"]["estimated_cost_per_page_usd"] == 0.07
    assert detectors["openrouter"]["models"] == {"detect": "x/one-shot"}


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


@pytest.mark.parametrize("mode", ["gridzoom", "openrouter"])
def test_quick_detect_response_and_job_carry_cloud_usage(env, monkeypatch, mode):
    _install(monkeypatch, {"prompt_tokens": 10, "completion_tokens": 2, "cost": 0.02})
    session = client.post("/api/upload", files={"file": ("a.png", _png(), "image/png")}).json()
    body = {"session_id": session["session_id"], "detection_mode": mode}
    cloud = client.post("/api/detect", json=body).json()["cloud"]
    assert cloud["detector"] == mode and cloud["cost_usd"] == pytest.approx(
        0.04 if mode == "gridzoom" else 0.02)
    job = _wait(client.post("/api/jobs/detect", json=body).json()["job_id"])
    assert job["result"]["cloud"]["cached"] is True and job["result"]["cloud"]["cost_usd"] == 0.0


def test_local_detector_has_no_cloud_usage(env):
    session = client.post("/api/upload", files={"file": ("a.png", _png(), "image/png")}).json()
    body = {"session_id": session["session_id"], "detection_mode": "scansplitterv5"}
    assert client.post("/api/detect", json=body).json()["cloud"] is None


def test_project_scan_stores_detection_usage(env, monkeypatch):
    _install(monkeypatch, {"prompt_tokens": 10, "completion_tokens": 2, "cost": 0.02})
    pid = client.post("/api/projects", json={"name": "Cloud"}).json()["id"]
    client.patch(f"/api/projects/{pid}", json={"settings": {"detection_mode": "gridzoom"}})
    upload = client.post(f"/api/projects/{pid}/scans?detect=false",
                         files=[("files", ("a.png", _png(), "image/png"))])
    sid = upload.json()["scans"][0]["id"]
    job = _wait(client.post(f"/api/projects/{pid}/scans/{sid}/detect").json()["job_id"])
    assert job["status"] == "succeeded", job
    scan = client.get(f"/api/projects/{pid}").json()["scans"][0]
    usage = scan["detection_usage"]
    assert usage["detector"] == "gridzoom" and usage["models"]["refine"] == "x/fixer"
    assert usage["cost_usd"] == pytest.approx(0.04) and usage["ts"]
    # partial patches (boxes only) keep the recorded cost
    client.patch(f"/api/projects/{pid}/scans/{sid}", json={"boxes": scan["boxes"]})
    kept = client.get(f"/api/projects/{pid}").json()["scans"][0]
    assert kept["detection_usage"]["cost_usd"] == pytest.approx(0.04)
    # a local re-detect clears it
    client.patch(f"/api/projects/{pid}", json={"settings": {"detection_mode": "scansplitterv5"}})
    _wait(client.post(f"/api/projects/{pid}/scans/{sid}/detect").json()["job_id"])
    assert client.get(f"/api/projects/{pid}").json()["scans"][0].get("detection_usage") is None


def test_prelabel_layers_store_usage_and_job_result_compares_cost(env, monkeypatch, tmp_path):
    from scansplitter.datasets import catalog as cat
    from scansplitter.datasets import prelabel

    monkeypatch.setenv("SCANSPLITTER_DATASETS", "1")
    monkeypatch.setenv("SCANSPLITTER_GRIDZOOM_COST_PER_IMAGE", "0.05")
    monkeypatch.setenv("SCANSPLITTER_VLM_COST_PER_IMAGE", "0.01")
    cat._catalogs.clear()
    catalog = cat.get_catalog()
    path = catalog.root / "items" / "1.png"
    path.parent.mkdir(parents=True, exist_ok=True)
    Image.new("RGB", (1200, 800), (200, 200, 200)).save(path)
    catalog.add_item({"id": "a" * 64, "file": "items/1.png", "width": 1200, "height": 800,
                      "source": "pool:test", "privacy": "public", "group": "g"})
    _install(monkeypatch, {"prompt_tokens": 10, "completion_tokens": 2, "cost": 0.02})
    result = prelabel.run_prelabel(catalog, ["a" * 64], ["vlm", "gridzoom"], False, 2,
                                   lambda *_: None, lambda: False)
    cost = result["cost"]
    assert cost["estimated_usd"] == pytest.approx(0.06) and cost["reported"] is True
    assert cost["actual_usd"] == pytest.approx(0.06) and cost["requests"] == 3
    layers = catalog.get_item("a" * 64)["prelabels"]
    assert layers["vlm"]["usage"]["detector"] == "vlm"
    assert layers["vlm"]["usage"]["models"] == {"detect": "x/one-shot"}
    assert layers["gridzoom"]["usage"]["models"]["overview"] == "x/finder"
    assert layers["gridzoom"]["usage"]["cost_usd"] == pytest.approx(0.04)
