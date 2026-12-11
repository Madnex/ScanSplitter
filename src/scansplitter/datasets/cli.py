"""Headless dataset commands: ``scansplitter datasets <import|prelabel|stats|export> ...``."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

from . import export, gridzoom_run, imports, prelabel
from . import score as score_mod
from . import snap as snap_mod
from .catalog import CatalogError, get_catalog


def add_parser(subparsers: argparse._SubParsersAction) -> None:
    parser = subparsers.add_parser(
        "datasets", help="Dataset catalog: import, prelabel, stats, export (developer tool)")
    sub = parser.add_subparsers(dest="datasets_command", required=True)

    imp = sub.add_parser("import", help="Import items (idempotent, keyed by sha256)")
    imp.add_argument("kind", choices=["pool", "benchmark", "projects", "folder"])
    imp.add_argument("--path", type=Path, help="folder to import (kind=folder)")
    imp.add_argument("--project", help="project id prefix (kind=projects; default all)")
    imp.add_argument("--group", help="group name for kind=folder (default: folder name)")

    pre = sub.add_parser("prelabel", help="Run detectors and compute disagreement/silver")
    pre.add_argument("--detectors", default="v7,v5", help="comma list of v7,v5,vlm")
    pre.add_argument("--source", help="restrict to a source (prefix match, e.g. pool)")
    pre.add_argument("--status", default="unlabeled,prelabeled", help="label statuses to run")
    pre.add_argument("--limit", type=int, help="process at most N items")
    pre.add_argument("--opt-in-private", action="store_true",
                     help="allow private items to be sent to the VLM")
    pre.add_argument("--confirm-vlm", type=int, metavar="N",
                     help="required for vlm: the exact number of images to be sent")

    gz = sub.add_parser("gridzoom", help="Grid+zoom OpenRouter pre-labels into layer 'gridzoom' (paid)")
    gridzoom_run.add_arguments(gz)

    sc = sub.add_parser("score", help="Score prelabel layers against gold (read-only)")
    score_mod.add_score_arguments(sc)

    sn = sub.add_parser("snap", help="Edge-snap a prelabel layer into another layer")
    snap_mod.add_snap_arguments(sn)

    st = sub.add_parser("stats", help="Counts, targets and gaps")
    st.add_argument("--json", action="store_true")

    ex = sub.add_parser("export", help="Export to manifest v2 (dry run unless --write)")
    ex.add_argument("--write", action="store_true", help="write the manifest")
    ex.add_argument("--include-silver", action="store_true")


def _print_stats(stats: dict[str, Any]) -> None:
    print(f"items: {stats['total']}  (schema v{stats['schema_version']})")
    print("tier x status:")
    for tier, row in stats["tier_status"].items():
        if any(row.values()):
            print(f"  {tier:<10}" + "  ".join(f"{k}={v}" for k, v in row.items() if v))
    print("sources: " + ", ".join(f"{k}={v}" for k, v in stats["by_source"].items()))
    for tier, t in stats["targets"].items():
        print(f"  {tier}: {t['gold']}/{t['scans_target']} gold, "
              f"{t['groups']}/{t['groups_target']} groups")
    print("locks: " + ", ".join(f"{k}={'locked' if v else 'open'}"
                                for k, v in stats["locks"].items()))
    if stats["gaps"]:
        print(f"gaps ({len(stats['gaps'])}): " + "; ".join(stats["gaps"][:8]) + " ...")


def run(args: argparse.Namespace) -> int:
    catalog = get_catalog()
    try:
        if args.datasets_command == "import":
            progress = lambda pct, stage: print(f"\r{pct:3d}% {stage}", end="", file=sys.stderr)  # noqa: E731
            if args.kind == "pool":
                result = imports.import_pool(catalog, progress)
            elif args.kind == "benchmark":
                result = imports.import_benchmark(catalog, progress=progress)
            elif args.kind == "projects":
                result = imports.import_projects(catalog, args.project, progress)
            else:
                if not args.path:
                    print("--path is required for folder imports", file=sys.stderr)
                    return 2
                result = imports.import_folder(catalog, args.path, args.group, progress)
            print(file=sys.stderr)
            print(json.dumps(result, indent=1))
        elif args.datasets_command == "prelabel":
            detectors = [d for d in args.detectors.split(",") if d]
            filters = {"status": args.status}
            if args.source:
                filters["source"] = args.source
            ids = catalog.item_ids(filters, "id", limit=args.limit or 1_000_000)
            if args.limit:
                ids = ids[: args.limit]
            if "vlm" in detectors:
                plan = prelabel.vlm_plan(catalog, ids, args.opt_in_private)
                print(f"VLM plan: {plan['eligible']} images to send "
                      f"(~${plan['estimated_cost_usd']}), {plan['blocked_private']} private "
                      "blocked", file=sys.stderr)
            progress = lambda pct, stage: print(f"\r{pct:3d}% {stage}", end="", file=sys.stderr)  # noqa: E731
            result = prelabel.run_prelabel(
                catalog, ids, detectors, args.opt_in_private, args.confirm_vlm, progress,
                lambda: False)
            print(file=sys.stderr)
            print(json.dumps(result, indent=1))
        elif args.datasets_command == "gridzoom":
            return gridzoom_run.run(catalog, args)
        elif args.datasets_command == "score":
            return score_mod.run_score(catalog, args)
        elif args.datasets_command == "snap":
            return snap_mod.run_snap(catalog, args)
        elif args.datasets_command == "stats":
            stats = catalog.stats()
            print(json.dumps(stats, indent=1)) if args.json else _print_stats(stats)
        elif args.datasets_command == "export":
            if args.write:
                result = export.write_export(catalog, args.include_silver, confirm=True)
            else:
                result = export.plan_export(catalog, args.include_silver)
            diff = result["diff"]
            print(f"target: {result['target']}\ncases: {result['cases']}  "
                  f"added={len(diff['added'])} removed={len(diff['removed'])} "
                  f"changed={len(diff['changed'])} unchanged={diff['unchanged']}")
            print(f"counts {diff['counts_before']} -> {diff['counts_after']}")
            for blocker in result["blockers"]:
                print(f"BLOCKED: {blocker}")
            print("written" if result.get("written") else
                  ("dry run: ok to write" if result["can_write"] else "dry run: cannot write"))
            return 0 if result["can_write"] else 1
    except CatalogError as error:
        print(f"error: {error}", file=sys.stderr)
        return 1
    return 0
