"""Score prelabel layers against gold (read-only): ``scansplitter datasets score``."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from ..benchmark_metrics import RotatedRect, score_rectangles
from .catalog import Catalog


def to_rotated(rect: list[float]) -> RotatedRect:
    cx, cy, w, h, angle = (float(v) for v in rect)
    return ((cx, cy), (w, h), angle)


def read_ids_file(path: Path) -> list[str]:
    """One id (or id prefix) per line; blank lines and ``#`` comments are ignored."""
    ids = []
    for line in Path(path).read_text().splitlines():
        token = line.split("#", 1)[0].strip()
        if token:
            ids.append(token)
    return ids


def resolve_gold_ids(catalog: Catalog, prefixes: list[str] | None = None,
                     tier: str | None = None) -> list[str]:
    """Gold item ids (public and private), optionally limited to id prefixes and a tier."""
    filters: dict[str, Any] = {"status": "gold"}
    if tier:
        filters["tier"] = tier
    ids = catalog.item_ids(filters, "id")
    if prefixes:
        ids = [i for i in ids if any(i.startswith(p) for p in prefixes)]
    return ids


def score_item(item: dict[str, Any], layer: str) -> dict[str, Any] | None:
    """Score one layer of one gold item; None when the layer or gold boxes are missing."""
    entry = item["prelabels"].get(layer)
    if entry is None or not item["gt_rects"]:
        return None
    return score_rectangles([to_rotated(r) for r in item["gt_rects"]],
                            [to_rotated(r) for r in entry["rects"]])


def aggregate(scores: list[dict[str, Any]]) -> dict[str, Any]:
    n = len(scores)
    if not n:
        return {"pages": 0}
    return {
        "pages": n,
        "box_quality": sum(s["box_quality"] for s in scores) / n,
        "mean_iou": sum(s["mean_iou"] for s in scores) / n,
        "strict_f1": sum(s["strict_f1"] for s in scores) / n,
        "count_correct": sum(bool(s["count_correct"]) for s in scores) / n,
        "all_iou_95": sum(1 for s in scores if s["worst_iou"] >= 0.95) / n,
    }


def score_layers(catalog: Catalog, layers: list[str], ids: list[str]) -> dict[str, Any]:
    """Per-layer aggregates and per-page scores over ``ids`` (pages lacking a layer are skipped)."""
    pages: dict[str, dict[str, dict[str, Any]]] = {layer: {} for layer in layers}
    for item_id in ids:
        item = catalog.get_item(item_id)
        for layer in layers:
            score = score_item(item, layer)
            if score is not None:
                pages[layer][item_id] = {**score, "tier": item["tier"]}
    summary = {layer: aggregate(list(p.values())) for layer, p in pages.items()}
    return {"summary": summary, "pages": pages}


def format_table(result: dict[str, Any]) -> str:
    head = (f"{'layer':<16}{'pages':>6}{'box_q':>8}{'meanIoU':>9}{'strictF1':>10}"
            f"{'count_ok':>10}{'all>=.95':>10}")
    lines = [head]
    for layer, s in result["summary"].items():
        if not s["pages"]:
            lines.append(f"{layer:<16}{0:>6}")
            continue
        lines.append(f"{layer:<16}{s['pages']:>6}{s['box_quality']:>8.3f}{s['mean_iou']:>9.3f}"
                     f"{s['strict_f1']:>10.3f}{s['count_correct']:>9.1%}{s['all_iou_95']:>10.1%}")
    return "\n".join(lines)


def format_worst(result: dict[str, Any], limit: int = 10) -> str:
    lines = []
    for layer, pages in result["pages"].items():
        lines.append(f"worst pages for {layer}:")
        for item_id, s in sorted(pages.items(), key=lambda kv: kv[1]["box_quality"])[:limit]:
            lines.append(f"  {item_id[:12]}  {s['tier']:<7} box_q={s['box_quality']:.3f} "
                         f"expected={s['expected']} detected={s['detected']} "
                         f"worst_iou={s['worst_iou']:.3f}")
    return "\n".join(lines)


def add_score_arguments(parser: Any) -> None:
    parser.add_argument("--layers", default="v7,haiku,claude,haiku_opus",
                        help="comma list of prelabel layers to score vs gold")
    parser.add_argument("--ids", type=Path, help="file of item ids or id prefixes, one per line")
    parser.add_argument("--tier", help="limit to a tier (dev, gate, sealed, unassigned)")
    parser.add_argument("--per-page", action="store_true", help="also list the worst pages")
    parser.add_argument("--json", type=Path, metavar="OUT", help="write the full result as JSON")


def run_score(catalog: Catalog, args: Any) -> int:
    import json

    layers = [x for x in args.layers.split(",") if x]
    ids = resolve_gold_ids(catalog, read_ids_file(args.ids) if args.ids else None, args.tier)
    result = score_layers(catalog, layers, ids)
    print(f"gold pages considered: {len(ids)}")
    print(format_table(result))
    if args.per_page:
        print(format_worst(result))
    if args.json:
        args.json.write_text(json.dumps(result, indent=1))
    return 0
