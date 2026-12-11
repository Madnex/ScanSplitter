from scansplitter.datasets.score import aggregate, format_table, score_item


def _item(gt, layers):
    return {"gt_rects": gt, "prelabels": layers}


def test_score_item_perfect_and_missing_layer():
    gt = [[100, 100, 80, 60, 0.0]]
    item = _item(gt, {"a": {"rects": gt}})
    assert score_item(item, "a")["box_quality"] == 1.0
    assert score_item(item, "missing") is None
    assert score_item(_item([], {"a": {"rects": gt}}), "a") is None


def test_aggregate_and_table():
    gt = [[100, 100, 80, 60, 0.0]]
    good = score_item(_item(gt, {"a": {"rects": gt}}), "a")
    bad = score_item(_item(gt, {"a": {"rects": []}}), "a")
    agg = aggregate([good, bad])
    assert agg["pages"] == 2 and agg["box_quality"] == 0.5 and agg["all_iou_95"] == 0.5
    assert "a" in format_table({"summary": {"a": agg}, "pages": {}})
