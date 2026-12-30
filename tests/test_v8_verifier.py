"""Small feature maps exercise the verifier without downloaded model weights."""

import numpy as np
import pytest

from benchmarks.v8.regions import training_regions
from scansplitter.detector_v8.verifier import cells, has_photo, pool, verify


def test_pool_clips_padding_and_follows_local_rotation():
    features = np.ones((3, 80, 80), dtype=np.float16)
    features[:, 40:, :] = 100
    size = (800, 400)
    box = [400, 390, 300, 120, 90]
    np.testing.assert_array_equal(pool(features, box, size), [1, 1, 1])
    mask = cells(box, size)
    assert not mask[40:].any()
    assert mask[30, 40] and not mask[39, 30]


def test_veto_requires_every_crop_to_be_confidently_negative():
    features = np.zeros((1, 80, 80), dtype=np.float32)
    features[:, :, 40:] = 1
    weights = np.array([1.0, 0.0])
    negative = [100, 100, 100, 100, 0]
    photo = [600, 400, 200, 200, 0]
    tiny = [600, 400, 2, 2, 0]
    assert verify(weights, features, [negative], (800, 800)) == []
    for second in (photo, tiny):
        boxes = [negative, second]
        assert verify(weights, features, boxes, (800, 800)) == boxes
    assert has_photo(weights, [np.array([0.5])])


def test_background_sampling_excludes_labeled_prints():
    size = (800, 800)
    photo = [230, 175, 180, 210, 35]
    occupied = cells(photo, size)
    samples = list(training_regions({"image_size": size, "rectangles": [photo]}))
    assert samples[0] == (photo, 1)
    assert len(samples) > 1
    for box, label in samples[1:]:
        assert label == 0
        assert not (cells(box, size) & occupied).any()


def test_training_keeps_album_siblings_together_and_folds_normalization():
    pytest.importorskip("torch")
    from benchmarks.v8.train_verifier import fit, folds

    cases = [{"group": str(i % 10)} for i in range(20)]
    other = [{"group": f"album-{i % 7}"} for i in range(21)]
    combined = cases + other
    seen = []
    for test in folds(cases, other):
        held = {combined[i]["group"] for i in test}
        assert all((c["group"] in held) == (i in test) for i, c in enumerate(combined))
        seen.extend(test)
    assert sorted(seen) == list(range(len(combined)))
    with pytest.raises(ValueError, match="Overlapping"):
        list(folds(cases, cases))
    weights = fit([[100, 4], [101, 4], [120, 4], [121, 4]], [0, 0, 1, 1])
    assert not has_photo(weights, [np.array([101, 4])])
    assert has_photo(weights, [np.array([120, 4])])
