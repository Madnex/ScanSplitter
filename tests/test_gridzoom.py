"""Grid+zoom pipeline tests. All HTTP is mocked; nothing here reaches OpenRouter."""

import hashlib
import io
import json
import urllib.error
from types import SimpleNamespace

import numpy as np
import pytest
from PIL import Image

from scansplitter import gridzoom, llm_detector
from scansplitter.datasets import catalog as cat
from scansplitter.datasets import cli as datasets_cli
from scansplitter.datasets import prelabel
from scansplitter.datasets.catalog import CatalogError

W, H = 3000, 2000


class _Response:
    def __init__(self, body):
        self.body = json.dumps(body).encode()

    def __enter__(self):
        return self

    def __exit__(self, *_a):
        return None

    def read(self):
        return self.body


def _chat(content, usage=None):
    body = {"choices": [{"message": {"content": json.dumps(content)}}]}
    if usage:
        body["usage"] = usage
    return body


def quad(x0, y0, x1, y1):
    return [[x0, y0], [x1, y0], [x1, y1], [x0, y1]]


class FakeApi:
    """Routes overview/refine requests; records every payload."""

    def __init__(self, overview, refine=None):
        self.overview = overview
        self.refine = refine or (lambda crops, call: {"crops": []})
        self.payloads = []
        self.refine_calls = 0

    def __call__(self, request, timeout):
        payload = json.loads(request.data)
        self.payloads.append(payload)
        content = payload["messages"][0]["content"]
        text = content[0]["text"]
        if text == gridzoom.OVERVIEW_PROMPT:
            return _Response(_chat(self.overview, {"prompt_tokens": 100, "completion_tokens": 20,
                                                   "cost": 0.05}))
        captions = [c["text"] for c in content[1:] if c["type"] == "text"]
        self.refine_calls += 1
        return _Response(_chat(self.refine(captions, self.refine_calls),
                               {"prompt_tokens": 200, "completion_tokens": 40, "cost": 0.04}))


@pytest.fixture
def api(monkeypatch, tmp_path):
    monkeypatch.setenv("SCANSPLITTER_LLM_CACHE_DIR", str(tmp_path / "cache"))
    monkeypatch.setenv("OPENROUTER_API_KEY", "key")

    def install(fake):
        monkeypatch.setattr(llm_detector.urllib.request, "urlopen", fake)
        return fake

    return install


def page():
    return Image.new("RGB", (W, H), "white")


def indexes(captions):
    return [int(c.split()[2].rstrip(":")) for c in captions]


def test_render_grid_labels_use_original_coordinates():
    img = np.full((H, W, 3), 255, np.uint8)
    out = gridzoom.render(img, (1000, 500, 2000, 1500), [quad(1100, 600, 1900, 1400)],
                          max_side=1100)
    assert max(out.shape[:2]) == 1100
    # magenta quad pixels exist; yellow grid exists
    assert ((out == [255, 0, 255]).all(axis=2)).any()
    assert ((out == [0, 230, 255]).all(axis=2)).any()


def test_crop_box_margin_and_clamp():
    assert gridzoom.crop_box(quad(100, 100, 1100, 600), W, H) == (5, 5, 1195, 695)
    assert gridzoom.crop_box(quad(10, 10, 110, 60), W, H)[:2] == (0, 0)


def test_fit_rects_matches_minarearect():
    (rect,) = gridzoom.fit_rects([quad(100, 200, 500, 400)])
    assert rect[:4] == [300.0, 300.0, 400.0, 200.0] or rect[:4] == [300.0, 300.0, 200.0, 400.0]


def test_parse_corners_rejects_malformed_and_clamps():
    assert gridzoom.parse_corners([[0, 0], [1, 1]], W, H) is None
    assert gridzoom.parse_corners([[0, 0], [1, 1], ["a", 2], [3, 3]], W, H) is None
    assert gridzoom.parse_corners([[0, 0], [0, 0], [0, 0], [0, 0]], W, H) is None
    assert gridzoom.parse_corners([[0, 0], [float("nan"), 0], [5, 5], [0, 5]], W, H) is None
    got = gridzoom.parse_corners([[-50, -5], [4000, 0], [4000, 3000], [0, 3000]], W, H)
    assert got == [[0, 0], [3000, 0], [3000, 2000], [0, 2000]]
    objs = [{"x": 1, "y": 1}, {"x": 90, "y": 1}, {"x": 90, "y": 90}, {"x": 1, "y": 90}]
    assert gridzoom.parse_corners(objs, W, H)[2] == [90, 90]


def test_message_json_tolerates_fences_and_prose():
    def wrap(text):
        return {"choices": [{"message": {"content": text}}]}

    assert gridzoom._message_json(wrap('```json\n{"a": 1}\n```')) == {"a": 1}
    assert gridzoom._message_json(wrap('Here you go: {"a": 2} done')) == {"a": 2}
    for bad in ("not json", "[1, 2]", ""):
        with pytest.raises(gridzoom.GridZoomError):
            gridzoom._message_json(wrap(bad))
    with pytest.raises(gridzoom.GridZoomError):
        gridzoom._message_json({"nope": 1})


def test_full_pipeline_maps_coordinates_and_reports_usage(api):
    fake = api(FakeApi(
        {"prints": [{"corners": quad(400, 300, 1400, 1100), "note": "rough"},
                    {"corners": quad(1800, 300, 2700, 1200)}], "page_note": "two prints"},
        lambda captions, call: {"crops": [
            {"index": 0, "is_print": True, "corners": quad(405, 305, 1395, 1095), "note": "ok"},
            {"index": 1, "is_print": True, "corners": quad(1800, 300, 2700, 1200)}]}))
    result = gridzoom.run_gridzoom(page(), gridzoom.GridZoomOptions(model="m/over", refine_model="m/ref"))
    assert [p["model"] for p in fake.payloads] == ["m/over", "m/ref"]
    assert all(p["temperature"] == 0 for p in fake.payloads)
    assert fake.payloads[0]["response_format"] == {"type": "json_object"}
    refine_content = fake.payloads[1]["messages"][0]["content"]
    assert sum(c["type"] == "image_url" for c in refine_content) == 2
    assert result.quads[0] == quad(405, 305, 1395, 1095)
    assert result.page_note == "two prints" and result.notes[0] == "ok"
    summary = result.summary()
    assert summary["requests"] == 2 and summary["cost_usd"] == pytest.approx(0.09)
    assert summary["refine_rounds"] == 1

    regions = gridzoom.regions_from_quads(result.quads, (W, H), 0.02, 0.8)
    assert len(regions) == 2
    assert regions[0].center == pytest.approx((900.0, 700.0))
    assert sorted(regions[0].size) == pytest.approx([790.0, 990.0])


def test_crop_captions_carry_index_and_original_coordinate_range(api):
    fake = api(FakeApi({"prints": [{"corners": quad(400, 300, 1400, 1100)}]}))
    gridzoom.run_gridzoom(page(), gridzoom.GridZoomOptions())
    texts = [c["text"] for c in fake.payloads[1]["messages"][0]["content"] if c["type"] == "text"]
    assert texts[1].startswith("Crop index 0: x 305..1495, y 205..1195")


def test_refine_batches_at_most_six_crops_per_request(api):
    prints = [{"corners": quad(100 + 300 * i, 100, 350 + 300 * i, 400)} for i in range(7)]

    def refine(captions, call):
        return {"crops": [{"index": i, "is_print": True,
                           "corners": prints[i]["corners"]} for i in indexes(captions)]}

    fake = api(FakeApi({"prints": prints}, refine))
    result = gridzoom.run_gridzoom(page(), gridzoom.GridZoomOptions())
    sizes = [len([c for c in p["messages"][0]["content"] if c["type"] == "image_url"])
             for p in fake.payloads[1:]]
    assert sizes == [6, 1] and len(result.quads) == 7


def test_second_round_only_for_quads_that_moved_more_than_one_percent(api):
    original = [quad(400, 300, 1400, 1100), quad(1800, 300, 2700, 1200)]
    rounds = {}

    def refine(captions, call):
        idx = indexes(captions)
        rounds[call] = idx
        if call == 1:  # print 0 moves 40 px (4% of 1000); print 1 moves 2 px (0.2%)
            return {"crops": [
                {"index": 0, "corners": quad(440, 300, 1400, 1100)},
                {"index": 1, "corners": quad(1802, 300, 2700, 1200)}]}
        return {"crops": [{"index": 0, "corners": quad(442, 301, 1400, 1100)}]}

    fake = api(FakeApi({"prints": [{"corners": q} for q in original]}, refine))
    result = gridzoom.run_gridzoom(page(), gridzoom.GridZoomOptions())
    assert rounds == {1: [0, 1], 2: [0]}
    assert fake.refine_calls == 2 and result.refine_rounds == 2
    assert result.quads[0] == quad(442, 301, 1400, 1100)


def test_extra_rounds_are_configurable_and_zero_means_single_refine(api):
    def refine(captions, call):
        return {"crops": [{"index": 0, "corners": quad(100 * call + 400, 300, 1400, 1100)}]}

    fake = api(FakeApi({"prints": [{"corners": quad(400, 300, 1400, 1100)}]}, refine))
    gridzoom.run_gridzoom(page(), gridzoom.GridZoomOptions(extra_rounds=0, use_cache=False))
    assert fake.refine_calls == 1


def test_not_a_print_is_dropped_and_indices_stay_consistent(api):
    prints = [{"corners": quad(100, 100, 600, 500)}, {"corners": quad(800, 100, 1300, 500)},
              {"corners": quad(1500, 100, 2000, 500)}]
    seen = {}

    def refine(captions, call):
        seen[call] = indexes(captions)
        if call == 2:
            return {"crops": [{"index": 1, "corners": quad(1500, 100, 2100, 500)}]}
        return {"crops": [{"index": 0, "corners": prints[0]["corners"]},
                          {"index": 1, "is_print": False, "note": "drawing"},
                          {"index": 2, "corners": quad(1500, 100, 2100, 500)}]}

    api(FakeApi({"prints": prints}, refine))
    result = gridzoom.run_gridzoom(page(), gridzoom.GridZoomOptions())
    assert len(result.quads) == 2
    assert result.quads[1] == quad(1500, 100, 2100, 500)
    # the moved third print is now index 1 for the second round
    assert seen[2] == [1]


def test_missing_or_bad_refine_entries_keep_the_overview_quad(api):
    prints = [{"corners": quad(100, 100, 600, 500)}, {"corners": quad(800, 100, 1300, 500)}]
    api(FakeApi({"prints": prints}, lambda c, n: {"crops": [
        {"index": 0, "corners": [[1, 2]]}, "junk", {"index": "x"}]}))
    result = gridzoom.run_gridzoom(page(), gridzoom.GridZoomOptions())
    assert result.quads == [p["corners"] for p in prints]


def test_empty_page_makes_only_the_overview_call(api):
    fake = api(FakeApi({"prints": [], "page_note": "blank"}))
    result = gridzoom.run_gridzoom(page(), gridzoom.GridZoomOptions())
    assert len(fake.payloads) == 1 and result.quads == [] and result.page_note == "blank"


@pytest.mark.parametrize("bad", [{"photos": []}, {"prints": "no"}])
def test_malformed_overview_raises_and_is_not_cached(api, bad, tmp_path):
    api(FakeApi(bad))
    with pytest.raises(gridzoom.GridZoomError):
        gridzoom.run_gridzoom(page(), gridzoom.GridZoomOptions())
    assert not list((tmp_path / "cache").glob("*.json"))


def test_malformed_refine_raises(api):
    api(FakeApi({"prints": [{"corners": quad(100, 100, 600, 500)}]},
                lambda c, n: {"nope": 1}))
    with pytest.raises(gridzoom.GridZoomError, match="crops"):
        gridzoom.run_gridzoom(page(), gridzoom.GridZoomOptions())


def test_cache_makes_a_repeat_run_free(api):
    fake = api(FakeApi({"prints": [{"corners": quad(400, 300, 1400, 1100)}]},
                       lambda c, n: {"crops": [{"index": 0, "corners": quad(400, 300, 1400, 1100)}]}))
    first = gridzoom.run_gridzoom(page(), gridzoom.GridZoomOptions())
    calls = len(fake.payloads)
    second = gridzoom.run_gridzoom(page(), gridzoom.GridZoomOptions())
    assert len(fake.payloads) == calls and second.quads == first.quads
    assert second.summary()["requests"] == 0 and second.summary()["cached_requests"] == 2
    gridzoom.run_gridzoom(page(), gridzoom.GridZoomOptions(model="other/model"))
    assert len(fake.payloads) > calls  # model is part of the key


def test_json_mode_rejected_with_400_retries_without_response_format(api):
    inner = FakeApi({"prints": []})
    state = {"first": True}

    def fake(request, timeout):
        if state["first"]:
            state["first"] = False
            raise urllib.error.HTTPError(
                request.full_url, 400, "bad", None,
                io.BytesIO(b'{"error": {"message": "response_format"}}'))
        return inner(request, timeout)

    api(fake)
    gridzoom.run_gridzoom(page(), gridzoom.GridZoomOptions())
    assert "response_format" not in inner.payloads[0]


def test_requires_api_key(monkeypatch):
    monkeypatch.delenv("OPENROUTER_API_KEY", raising=False)
    with pytest.raises(llm_detector.OpenRouterConfigurationError):
        gridzoom.detect_photos_gridzoom(page())


def test_model_configuration(monkeypatch):
    monkeypatch.delenv("SCANSPLITTER_GRIDZOOM_MODEL", raising=False)
    monkeypatch.delenv("SCANSPLITTER_GRIDZOOM_REFINE_MODEL", raising=False)
    monkeypatch.setenv("OPENROUTER_MODEL", "a/base")
    assert gridzoom.gridzoom_model() == gridzoom.gridzoom_refine_model() == "a/base"
    monkeypatch.setenv("SCANSPLITTER_GRIDZOOM_MODEL", "b/cheap")
    assert gridzoom.gridzoom_refine_model() == "b/cheap"
    monkeypatch.setenv("SCANSPLITTER_GRIDZOOM_REFINE_MODEL", "c/strong")
    assert (gridzoom.gridzoom_model(), gridzoom.gridzoom_refine_model()) == ("b/cheap", "c/strong")


def test_detect_regions_dispatch_filters_by_area(api):
    from scansplitter.detection import detect_regions

    api(FakeApi({"prints": [{"corners": quad(400, 300, 1400, 1100)},
                            {"corners": quad(10, 10, 60, 60)}]},
                lambda c, n: {"crops": []}))
    regions = detect_regions(page(), "gridzoom", 0.02, 0.8)
    assert len(regions) == 1 and gridzoom.pop_last_result().summary()["requests"] == 2


# --- dataset integration -----------------------------------------------------------


@pytest.fixture
def catalog(tmp_path, monkeypatch):
    monkeypatch.setenv("SCANSPLITTER_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("SCANSPLITTER_DATASETS", "1")
    cat._catalogs.clear()
    return cat.get_catalog()


def add_item(catalog, n, **fields):
    path = catalog.root / "items" / f"{n}.png"
    path.parent.mkdir(parents=True, exist_ok=True)
    Image.new("RGB", (1200, 800), (200, 200, 200)).save(path)
    item = {"id": hashlib.sha256(str(n).encode()).hexdigest(), "file": f"items/{n}.png",
            "width": 1200, "height": 800, "source": "pool:test", "privacy": "public",
            "group": "g", **fields}
    catalog.add_item(item)
    return item["id"]


def test_gridzoom_is_an_external_detector_with_privacy_and_confirmation(catalog, monkeypatch):
    private = add_item(catalog, 1, privacy="private")
    public = add_item(catalog, 2)
    monkeypatch.setenv("OPENROUTER_API_KEY", "key")
    monkeypatch.setenv("SCANSPLITTER_GRIDZOOM_COST_PER_IMAGE", "0.09")
    calls = []

    def detect(name, image):
        calls.append(name)
        return [SimpleNamespace(center=(100.0, 100.0), size=(50.0, 40.0), angle=0.0)]

    monkeypatch.setitem(prelabel.DETECT_FUNCTIONS, "default", detect)
    plan = prelabel.vlm_plan(catalog, [private, public], False, ("gridzoom",))
    assert (plan["eligible"], plan["blocked_private"]) == (1, 1)
    assert plan["estimated_cost_usd"] == 0.09
    with pytest.raises(prelabel.PrivacyError):
        prelabel.prelabel_item(catalog, private, ["gridzoom"])
    with pytest.raises(CatalogError, match="not confirmed"):
        prelabel.run_prelabel(catalog, [private, public], ["gridzoom"], False, None,
                              lambda *_: None, lambda: False)
    result = prelabel.run_prelabel(catalog, [private, public], ["gridzoom"], False, 1,
                                   lambda *_: None, lambda: False)
    assert calls == ["gridzoom"] and result["vlm_skipped_private"] == 1
    item = catalog.get_item(public)
    assert item["prelabels"]["gridzoom"]["rects"] == [[100.0, 100.0, 50.0, 40.0, 0.0]]
    assert item["label_status"] == "prelabeled" and item["disagreement"] is None
    # a second run does not pay again
    assert prelabel.vlm_plan(catalog, [public], False, ("gridzoom",))["eligible"] == 0


def test_prelabel_api_accepts_gridzoom_and_requires_confirmation(catalog, monkeypatch):
    from fastapi.testclient import TestClient

    from scansplitter.api import app

    item = add_item(catalog, 3)
    monkeypatch.setenv("OPENROUTER_API_KEY", "key")
    client = TestClient(app)
    body = {"ids": [item], "detectors": ["gridzoom"]}
    plan = client.post("/api/datasets/prelabel/plan", json=body).json()
    assert plan["uses_vlm"] and plan["vlm"]["eligible"] == 1
    assert client.post("/api/datasets/prelabel", json=body).status_code == 409


def test_cli_dry_run_writes_images_and_changes_nothing(catalog, tmp_path, capsys, monkeypatch):
    monkeypatch.delenv("OPENROUTER_API_KEY", raising=False)
    first, second = add_item(catalog, 4), add_item(catalog, 5)
    ids_file = tmp_path / "ids.txt"
    ids_file.write_text(f"# comment\n{first[:10]}\n{second}\n")

    def boom(*_a, **_k):
        raise AssertionError("network used in a dry run")

    monkeypatch.setattr(llm_detector.urllib.request, "urlopen", boom)
    import argparse

    parser = argparse.ArgumentParser()
    datasets_cli.add_parser(parser.add_subparsers(dest="command"))
    out = tmp_path / "dry"
    args = parser.parse_args(["datasets", "gridzoom", "--ids", str(ids_file), "--dry-run",
                              "--out", str(out)])
    assert datasets_cli.run(args) == 0
    assert (out / "overview_prompt.txt").read_text() == gridzoom.OVERVIEW_PROMPT
    assert len(list(out.glob("*_overview.png"))) == 2
    assert catalog.get_item(first)["prelabels"] == {}
    capsys.readouterr()

    real = parser.parse_args(["datasets", "gridzoom", "--limit", "1"])
    assert datasets_cli.run(real) == 1  # no API key configured
    monkeypatch.setenv("OPENROUTER_API_KEY", "key")
    assert datasets_cli.run(real) == 2  # missing --confirm
