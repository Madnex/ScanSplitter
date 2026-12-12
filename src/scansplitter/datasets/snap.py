"""Run classical edge snapping over a prelabel layer: ``scansplitter datasets snap``."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import cv2

from ..edge_snap import snap_rects
from .catalog import Catalog, CatalogError, now_iso
from .score import read_ids_file


def snap_layer(catalog: Catalog, source: str, target: str, ids: list[str],
               progress: Any = None) -> dict[str, Any]:
    """Write ``target`` = edge-snapped ``source`` for every item in ``ids`` that has ``source``.

    Gold items are fine to process (apply_prelabels never touches gold boxes)."""
    done = skipped = moved = sides = 0
    for n, item_id in enumerate(ids):
        item = catalog.get_item(item_id)
        entry = item["prelabels"].get(source)
        if not entry:
            skipped += 1
            continue
        if entry.get("rects"):
            image = cv2.imread(str(catalog.item_path(item)), cv2.IMREAD_COLOR)
            if image is None:
                skipped += 1
                continue
            rects, info = snap_rects(image, entry["rects"])
        else:  # keep empty pages empty so the layers cover the same pages
            rects, info = [], {"sides_moved": 0, "sides_total": 0}
        layer = {"rects": rects, "model": f"edge_snap({source})", "ts": now_iso(),
                 "note": f"sides moved {info['sides_moved']}/{info['sides_total']}"}
        catalog.apply_prelabels(item_id, {target: layer}, item["disagreement"],
                                item["consensus"], None, False)
        done += 1
        moved += info["sides_moved"]
        sides += info["sides_total"]
        if progress:
            progress(round(100 * (n + 1) / len(ids)), f"snap {item_id[:8]}")
    return {"snapped_pages": done, "skipped": skipped, "sides_moved": moved, "sides_total": sides}


def add_snap_arguments(parser: Any) -> None:
    parser.add_argument("--source", required=True, help="layer to snap, e.g. haiku")
    parser.add_argument("--target", required=True, help="layer to write, e.g. haiku_snap")
    parser.add_argument("--ids", type=Path,
                        help="file of item ids or id prefixes")
    parser.add_argument("--tier", help="limit to a tier")


def run_snap(catalog: Catalog, args: Any) -> int:
    import json
    import sys

    if args.source == args.target:
        raise CatalogError("--source and --target must differ")
    filters: dict[str, Any] = {}
    if args.tier:
        filters["tier"] = args.tier
    ids = catalog.item_ids(filters, "id")
    if args.ids:
        prefixes = read_ids_file(args.ids)
        ids = [i for i in ids if any(i.startswith(p) for p in prefixes)]
    progress = lambda pct, stage: print(f"\r{pct:3d}% {stage}", end="", file=sys.stderr)  # noqa: E731
    result = snap_layer(catalog, args.source, args.target, ids, progress)
    print(file=sys.stderr)
    print(json.dumps(result, indent=1))
    return 0
