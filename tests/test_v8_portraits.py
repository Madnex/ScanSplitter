import numpy as np
import pytest

from benchmarks.v8.portrait_data import cutout, measure, validate


def page(source, ident, split):
    return dict(group=source, id=ident, split=split, regions=[{"photo": True}])


def test_separate_new_sources_and_scans():
    train = page("album1", "x", "train")
    test = page("album2", "y", "test")
    validate([train, test], [])
    with pytest.raises(ValueError, match="split"):
        validate([train, test, page("album1", "z", "test")], [])
    for source, ident in [("album2", "z"), ("different", "x")]:
        with pytest.raises(ValueError, match="previous"):
            validate([train, test], [page(source, ident, "train")])


def test_cutout_is_seeded_and_leaves_original_untouched():
    tile = np.full((140, 140, 3), 128, dtype=np.uint8)
    view = cutout(tile, np.random.default_rng(42))
    assert view.shape == tile.shape and view.dtype == tile.dtype
    assert np.array_equal(view, cutout(tile, np.random.default_rng(42)))
    assert not np.array_equal(view, tile)
    assert (tile == 128).all()


def test_measure_distinguishes_undecided_crops():
    scores = np.array([-1, 0, 1, 2, 3, 4])
    result = measure(scores, np.array([0, 0, 0, 1, 1, 1]))
    assert result["photos"] == dict(n=3, above_two=2, below_zero=0)
    assert result["other"] == dict(n=3, above_two=0, below_zero=1)
