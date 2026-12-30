"""Public prelabels stay outside the protected benchmark."""

import hashlib
import json

import pytest

from benchmarks.v8.archive_data import archive_cases, splits


def test_study_holds_out_whole_albums_and_scores_each_page_once():
    base = [{"group": str(i // 2)} for i in range(14)]
    extra = [{"group": f"ia:{i // 3}"} for i in range(17)]
    cases = base + extra
    tested = []
    for name, fold, train, test in splits(base, extra):
        assert 0 <= fold < 5
        assert {cases[i]["group"] for i in test}.isdisjoint(cases[i]["group"] for i in train)
        assert sorted(train + test) == list(range(len(cases)))
        assert all((i < len(base)) == (name == "dev") for i in test)
        tested.extend(test)
    assert sorted(tested) == list(range(len(cases)))


def test_refuse_album_overlap():
    with pytest.raises(ValueError, match="both populations"):
        list(splits([{"group": "same"}], [{"group": "same"}]))


def test_verify_public_files_and_reject_duplicates(tmp_path):
    root = tmp_path / "pages"
    root.mkdir()
    img = root / "page.jpg"
    img.write_bytes(b"page")
    case = {
        "id": hashlib.sha256(img.read_bytes()).hexdigest(),
        "image": img.name,
        "group": "ia:album",
    }
    manifest = root / "pages.json"
    manifest.write_text(json.dumps([case]))
    assert archive_cases(root)[0]["image"] == str(img.resolve())
    manifest.write_text(json.dumps([case, case]))
    with pytest.raises(ValueError, match="Duplicate"):
        archive_cases(root)
    manifest.write_text(json.dumps([case]))
    img.write_bytes(b"different page")
    with pytest.raises(ValueError, match="checksum"):
        archive_cases(root)
    img.rename(tmp_path / img.name)
    manifest.write_text(json.dumps([{**case, "image": "../page.jpg"}]))
    with pytest.raises(ValueError, match="path"):
        archive_cases(root)


def test_weak_cover_filter_keeps_strong_single_print():
    import numpy as np

    from scansplitter.detector_v8.geometry import target
    from scansplitter.detector_v8.local import decode

    size = (800, 800)
    mask = target([[400, 400, 480, 480, 0]], size)
    gray = np.full(size, 120, np.uint8)
    assert decode(mask * 0.57, gray, size)
    assert not decode(mask * 0.57, gray, size, archive_filter=True)
    assert decode(mask, gray, size, archive_filter=True)


def test_bright_background_cutout_filter_respects_contrast(monkeypatch):
    import numpy as np

    from scansplitter.detector_v8 import postprocess

    gray = np.zeros((600, 600), np.uint8)
    boxes = [[140, 310, 160, 240, 0], [420, 310, 160, 240, 0]]
    monkeypatch.setattr(postprocess, "evidence", lambda g, b: (10, 190, 20 if b[0] == 140 else 100))
    monkeypatch.setattr(postprocess, "isolated_cutout", lambda *args: True)
    assert postprocess.filter_boxes(gray, boxes) == boxes[1:]
    assert postprocess.filter_boxes(gray, boxes, protect_contrast=True) == boxes


def test_blind_interval_resamples_whole_albums_and_pairs_pages():
    from benchmarks.v8.blind_study import interval

    pages = [{"id": i, "group": i // 2, "box_quality": i % 2} for i in range(10)]
    assert interval(pages) == [0.5, 0.5]
    assert interval(pages, pages) == [0, 0]
    with pytest.raises(ValueError, match="Mismatched"):
        interval(pages, pages[::-1])
