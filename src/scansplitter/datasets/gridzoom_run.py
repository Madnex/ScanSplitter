"""``scansplitter datasets gridzoom``: grid+zoom pre-labels (layer ``gridzoom``) from the CLI."""

from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

import cv2
from PIL import Image

from .. import gridzoom
from . import prelabel
from .catalog import Catalog, CatalogError


def add_arguments(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--ids", type=Path, help="file with one item id (or id prefix) per line")
    parser.add_argument("--tier", help="restrict to a tier (dev, gate, sealed, unassigned)")
    parser.add_argument("--model", help="overview model (default: SCANSPLITTER_GRIDZOOM_MODEL)")
    parser.add_argument("--refine-model",
                        help="refine model (default: SCANSPLITTER_GRIDZOOM_REFINE_MODEL)")
    parser.add_argument("--preset", help="model preset id: opus, sonnet, haiku, haiku-opus "
                        "(overrides --model/--refine-model)")
    parser.add_argument("--limit", type=int, help="process at most N items")
    parser.add_argument("--dry-run", action="store_true",
                        help="render the prompts and images to --out; no API call, no label change")
    parser.add_argument("--out", type=Path, default=Path("gridzoom-dryrun"),
                        help="dry-run output folder (default: ./gridzoom-dryrun)")
    parser.add_argument("--opt-in-private", action="store_true",
                        help="allow private items to be sent to OpenRouter")
    parser.add_argument("--confirm", type=int, metavar="N",
                        help="required for a real run: the exact number of images to be sent")


def _resolve_ids(catalog: Catalog, args: argparse.Namespace) -> list[str]:
    filters = {"tier": args.tier} if args.tier else {}
    all_ids = catalog.item_ids(filters, "id", limit=1_000_000)
    if args.ids:
        wanted = [line.strip() for line in args.ids.read_text().splitlines()
                  if line.strip() and not line.startswith("#")]
        chosen: list[str] = []
        known = set(all_ids)
        for token in wanted:
            matches = [i for i in all_ids if i == token] or [i for i in all_ids if i.startswith(token)]
            if len(matches) != 1:
                print(f"skipping {token!r}: matches {len(matches)} items", file=sys.stderr)
                continue
            if matches[0] in known and matches[0] not in chosen:
                chosen.append(matches[0])
        all_ids = chosen
    return all_ids[: args.limit] if args.limit else all_ids


def _dry_run(catalog: Catalog, ids: list[str], out: Path) -> dict:
    """Write the overview image and prompt, plus refine crops seeded with local v7 boxes."""
    from ..detector_v7 import detect_photos_v7

    out.mkdir(parents=True, exist_ok=True)
    Image.MAX_IMAGE_PIXELS = 300_000_000
    (out / "overview_prompt.txt").write_text(gridzoom.OVERVIEW_PROMPT)
    (out / "refine_prompt.txt").write_text(gridzoom.REFINE_PROMPT)
    written = []
    for item_id in ids:
        item = catalog.get_item(item_id)
        with Image.open(catalog.item_path(item)) as handle:
            image = handle.convert("RGB")
        prompt, images = gridzoom.overview_request(image)
        stem = item_id[:8]
        (out / f"{stem}_overview.png").write_bytes(images[0][1])
        bgr = gridzoom._to_bgr(image)
        height, width = bgr.shape[:2]
        # A real run refines the model's own quads; v7 stands in so the crops can be inspected.
        quads = [cv2.boxPoints((r.center, r.size, r.angle)).astype(float).tolist()
                 for r in detect_photos_v7(image)[:6]]
        crops = gridzoom._refine_images(bgr, quads, range(len(quads)), width, height)
        for index, caption, png in crops:
            (out / f"{stem}_refine{index}.png").write_bytes(png)
            (out / f"{stem}_refine{index}.txt").write_text(caption + "\n")
        written.append({"id": item_id, "overview": f"{stem}_overview.png", "refine_crops": len(crops)})
    return {"out": str(out), "items": written}


def run(catalog: Catalog, args: argparse.Namespace) -> int:
    if args.model:
        os.environ["SCANSPLITTER_GRIDZOOM_MODEL"] = args.model
    if args.refine_model:
        os.environ["SCANSPLITTER_GRIDZOOM_REFINE_MODEL"] = args.refine_model
    preset = getattr(args, "preset", None)
    try:
        prelabel.check_preset(preset)
    except CatalogError as error:
        print(f"error: {error}", file=sys.stderr)
        return 1
    ids = _resolve_ids(catalog, args)
    if not ids:
        print("no items selected", file=sys.stderr)
        return 1
    if args.dry_run:
        print(json.dumps(_dry_run(catalog, ids, args.out), indent=1))
        print("dry run: nothing was sent and no label changed", file=sys.stderr)
        return 0
    plan = prelabel.vlm_plan(catalog, ids, args.opt_in_private, ("gridzoom",), preset)
    print(f"gridzoom plan: {plan['eligible']} images to send to OpenRouter ({plan['model']}), "
          f"~${plan['estimated_cost_usd']}, {plan['blocked_private']} private blocked",
          file=sys.stderr)
    if not plan["configured"]:
        print("error: OPENROUTER_API_KEY is not configured", file=sys.stderr)
        return 1
    if args.confirm != plan["eligible"]:
        print(f"not confirmed: re-run with --confirm {plan['eligible']} to spend the money "
              "(or use --dry-run)", file=sys.stderr)
        return 2
    progress = lambda pct, stage: print(f"\r{pct:3d}% {stage}", end="", file=sys.stderr)  # noqa: E731
    try:
        result = prelabel.run_prelabel(catalog, ids, ["gridzoom"], args.opt_in_private,
                                       args.confirm, progress, lambda: False, preset)
    except CatalogError as error:
        print(f"error: {error}", file=sys.stderr)
        return 1
    print(file=sys.stderr)
    print(json.dumps(result, indent=1))
    return 0
