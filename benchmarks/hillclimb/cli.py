"""Command line: ``uv run python -m benchmarks.hillclimb <command>``.

PROTECTED (see integrity.py): dispatch only; the gate/sealed commands print nothing but
what gate.py / sealed.py return.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

import numpy as np

from . import export, gate, guard, integrity, ledger, paths, sealed, stats
from . import manifest as mf
from .evaluator import Candidate, cache_roots, evaluate_tier, serial_runtimes, strip_private


def _candidate_args(parser: argparse.ArgumentParser, prefix: str = "") -> None:
    parser.add_argument(f"--{prefix}detector", default=None, help="v3|v4|v5|v7|module:function")
    parser.add_argument(f"--{prefix}config", default=None, help="JSON object")
    parser.add_argument(f"--{prefix}config-file", type=Path, default=None)


def _candidate(args: argparse.Namespace, prefix: str = "", fallback: dict | None = None):
    attr = prefix.replace("-", "_")
    detector = getattr(args, f"{attr}detector")
    raw = getattr(args, f"{attr}config")
    file = getattr(args, f"{attr}config_file")
    if detector is None and raw is None and file is None and fallback is not None:
        return Candidate(fallback["detector"], fallback["config"])
    config = json.loads(file.read_text()) if file else json.loads(raw) if raw else {}
    return Candidate(detector or "v7", config)


def _incumbent_state_path() -> Path:
    return paths.state_dir() / "incumbent.json"


def _incumbent(args: argparse.Namespace) -> Candidate:
    fallback = {"detector": "v7", "config": {}}
    if _incumbent_state_path().exists():
        fallback = json.loads(_incumbent_state_path().read_text())
    return _candidate(args, "incumbent-", fallback)


def _print_aggregate(agg: dict[str, Any]) -> None:
    print(
        f"scans={agg['scans']}  mean_BQ={agg['mean_bq']:.4f}  zero_edit={agg['zero_edit_rate']:.3f}"
        f"  F1@.5={agg['f1_50']:.3f}  F1@.85={agg['f1_85']:.3f}  count_acc={agg['count_accuracy']:.3f}"
        f"  coverage={agg['coverage']:.3f}  tightness={agg['tightness']:.3f}"
    )
    mass = "  ".join(f"{k}={v:.2f} ({agg['error_mass_share'][k]:.0%})"
                     for k, v in agg["error_mass"].items())
    print(f"error mass: {mass}")
    print(f"runtime p50={agg['runtime_p50']:.2f}s  p95={agg['runtime_p95']:.2f}s "
          "(parallel timings; inflated, see serial timing in compare/accept)")


def cmd_build_manifest(args) -> int:
    target = paths.manifest_path()
    if target.exists() and not args.force:
        print(f"{target} exists; the tier assignment is generated once (use --force)",
              file=sys.stderr)
        return 1
    manifest = mf.build_from_inner(json.loads(paths.inner_manifest_path().read_text()))
    mf.save(manifest, target)
    groups = sorted({c["group"] for c in manifest["cases"]})
    print(f"wrote {target}: {len(manifest['cases'])} cases, groups {groups}, all in dev")
    print(f"assignment_sha256 {manifest['assignment_sha256']}")
    return 0


def cmd_export(args) -> int:
    result = export.export_project(
        args.project, args.group, args.tier, args.annotation_status
    )
    print(json.dumps(result))
    return 0


def cmd_evaluate(args) -> int:
    if args.tier != "dev":
        print("evaluate only runs on tier=dev; use `gate` / `sealed` for the other tiers",
              file=sys.stderr)
        return 2
    cand = _candidate(args)
    result = evaluate_tier(cand, "dev", workers=args.workers, use_cache=not args.no_cache)
    agg = result["aggregate"]
    if args.per_scan:
        for r in strip_private(result["rows"]):
            print(f"{r['id']:34s} {r['group']:8s} BQ={r['box_quality']:.3f} "
                  f"F1.5={r['f1_50']:.2f} F1.85={r['f1_85']:.2f} "
                  f"count={'y' if r['count_correct'] else 'N'} cov={r['coverage']:.3f} "
                  f"tight={r['tightness']:.3f} zero_edit={'y' if r['zero_edit'] else 'n'} "
                  f"{r['error_class']}")
    _print_aggregate(agg)
    print(f"wall={result['wall_seconds']:.1f}s workers={result['workers']} "
          f"cache_hits={result['cache_hits']}/{agg['scans']}")
    if not args.no_ledger:
        ledger.append(cand.describe(), agg, "evaluated", args.rationale)
    if args.output:
        args.output.write_text(json.dumps(
            {**result, "rows": strip_private(result["rows"])}, indent=1))
    return 0


def _compare(args, cand: Candidate, inc: Candidate) -> dict[str, Any]:
    c = evaluate_tier(cand, "dev", workers=args.workers)
    i = evaluate_tier(inc, "dev", workers=args.workers)
    runtime_p95 = c["aggregate"]["runtime_p95"]
    if not args.no_serial_timing:
        cases = mf.cases_for_tier(mf.load(), "dev")
        times = serial_runtimes(cand, cases, cache_roots("dev")[1])
        runtime_p95 = float(np.percentile(times, 95))
        c["aggregate"]["runtime_p95_serial"] = runtime_p95
    drop = None
    guard_detail = None
    if args.synthetic_guard:
        guard_detail = guard.synthetic_drop(
            cand, inc, workers=args.workers,
            suites=tuple(args.synthetic_suites.split(",")),
        )
        drop = guard_detail["drop"]
    rule = stats.acceptance_rule(
        [r["box_quality"] for r in c["rows"]],
        [r["box_quality"] for r in i["rows"]],
        runtime_p95,
        synthetic_drop=drop,
    )
    rule["synthetic"] = guard_detail
    return {"candidate": c, "incumbent": i, "rule": rule}


def _print_rule(rule: dict[str, Any]) -> None:
    b = rule["bootstrap"]
    print(f"paired bootstrap: mean_diff={b['mean_diff']:+.4f} lower90={b['lower90']:+.4f} "
          f"95% CI [{b['ci95_low']:+.4f}, {b['ci95_high']:+.4f}] n={b['n']}")
    for c in rule["checks"]:
        mark = "skip" if c["passed"] is None else "pass" if c["passed"] else "FAIL"
        print(f"  [{mark}] {c['name']}: {c['detail']}")
    print("dev acceptance rule:", "PASS" if rule["accepted"] else "FAIL")


def cmd_compare(args) -> int:
    out = _compare(args, _candidate(args), _incumbent(args))
    print("candidate:")
    _print_aggregate(out["candidate"]["aggregate"])
    print("incumbent:")
    _print_aggregate(out["incumbent"]["aggregate"])
    _print_rule(out["rule"])
    return 0


def cmd_accept(args) -> int:
    integrity.require_intact()
    cand, inc = _candidate(args), _incumbent(args)
    out = _compare(args, cand, inc)
    rule = out["rule"]
    _print_rule(rule)
    decision, gate_result = "rejected", None
    if rule["accepted"]:
        decision = "dev_passed"
        if args.use_gate:
            gate_result = gate.query(cand, workers=args.workers)
            print(f"gate: {gate_result['decision']} score={gate_result['score']:.2f}")
            decision = "accepted" if gate_result["decision"] == "accept" else "rejected_by_gate"
        else:
            decision = "accepted"
    number = ledger.next_number() if decision == "accepted" else None
    comparison = {"bootstrap": rule["bootstrap"], "checks": rule["checks"],
                  "gain": rule["gain"], "loss": rule["loss"], "incumbent": inc.describe()}
    ledger.append(cand.describe(), out["candidate"]["aggregate"], decision, args.rationale,
                  gate_result, comparison, number)
    if decision == "accepted":
        _incumbent_state_path().write_text(json.dumps(cand.describe(), indent=1))
        if args.tag:
            print("tagged", ledger.tag_accepted(number))
    print("decision:", decision)
    return 0 if decision == "accepted" else 1


def cmd_gate(args) -> int:
    integrity.require_intact()
    cand = _candidate(args) if args.detector or args.config or args.config_file else _incumbent(args)
    result = gate.query(cand, baseline=args.baseline, workers=args.workers, set_budget=args.budget)
    print(f"{result['decision']} {result['score']:.2f}")
    return 0


def cmd_sealed(args) -> int:
    integrity.require_intact()
    entry = sealed.run(_candidate(args), args.confirm_human_milestone, args.note,
                       workers=args.workers)
    for r in entry["rows"]:
        print(f"{r['id']:34s} {r['group']:8s} BQ={r['box_quality']:.3f} "
              f"count={'y' if r['count_correct'] else 'N'} zero_edit={'y' if r['zero_edit'] else 'n'}"
              f" {r['error_class']}")
    _print_aggregate(entry["aggregate"])
    print("appended to", paths.state_dir() / "sealed_log.jsonl")
    return 0


def cmd_verify(args) -> int:
    if args.update:
        if not args.human:
            print("--update needs --human: only a human may re-pin the judge", file=sys.stderr)
            return 2
        integrity.update()
        print("protected_hashes.json updated")
        return 0
    bad = integrity.mismatches()
    if bad:
        print("PROTECTED FILES CHANGED:", *bad, sep="\n  ")
        return 1
    print(f"ok: {len(integrity.PROTECTED)} protected files match")
    return 0


def cmd_optimize(args) -> int:
    from . import optimize

    summary = optimize.run(
        n_trials=args.trials,
        time_budget_s=args.time_budget_min * 60 if args.time_budget_min else None,
        workers=args.workers, seed=args.seed,
    )
    print(json.dumps(summary, indent=1))
    return 0


def cmd_ledger(args) -> int:
    for row in ledger.rows()[-args.last:]:
        agg = row["dev"]
        print(f"{row['time']} #{row['number']} {row['decision']:16s} mean_BQ={agg['mean_bq']:.4f} "
              f"zero_edit={agg['zero_edit_rate']:.3f} {json.dumps(row['candidate']['config'])[:80]}")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m benchmarks.hillclimb")
    sub = parser.add_subparsers(dest="command", required=True)

    def add(name, fn, help_):
        p = sub.add_parser(name, help=help_)
        p.set_defaults(fn=fn)
        return p

    p = add("build-manifest", cmd_build_manifest, "manifest-inner.json -> manifest-v2.json")
    p.add_argument("--force", action="store_true")

    p = add("export-project", cmd_export, "add approved scans of a project as cases")
    p.add_argument("--project", required=True)
    p.add_argument("--group", required=True)
    p.add_argument("--tier", required=True, choices=mf.TIERS)
    p.add_argument("--annotation-status", default=export.DEFAULT_STATUS)

    p = add("evaluate", cmd_evaluate, "evaluate a candidate on the dev tier")
    _candidate_args(p)
    p.add_argument("--tier", default="dev")
    p.add_argument("--workers", type=int, default=6)
    p.add_argument("--per-scan", action="store_true")
    p.add_argument("--no-cache", action="store_true")
    p.add_argument("--no-ledger", action="store_true")
    p.add_argument("--rationale", default="")
    p.add_argument("--output", type=Path)

    for name, fn, help_ in (
        ("compare", cmd_compare, "dev acceptance rule: candidate vs incumbent"),
        ("accept", cmd_accept, "dev rule (+ optional gate), ledger row, optional git tag"),
    ):
        p = add(name, fn, help_)
        _candidate_args(p)
        _candidate_args(p, "incumbent-")
        p.add_argument("--workers", type=int, default=6)
        p.add_argument("--no-serial-timing", action="store_true",
                       help="judge runtime p95 on the (inflated) parallel timings")
        p.add_argument("--synthetic-guard", action="store_true")
        p.add_argument("--synthetic-suites", default=",".join(guard.DEFAULT_SUITES))
        if name == "accept":
            p.add_argument("--use-gate", action="store_true")
            p.add_argument("--tag", action="store_true")
            p.add_argument("--rationale", default="")

    p = add("gate", cmd_gate, "ladder gate: prints only accept/reject and score")
    _candidate_args(p)
    _candidate_args(p, "incumbent-")
    p.add_argument("--workers", type=int, default=6)
    p.add_argument("--baseline", action="store_true", help="record the first rung")
    p.add_argument("--budget", type=int, default=None, help="set the total query budget")

    p = add("sealed", cmd_sealed, "human milestone evaluation of the sealed tier")
    _candidate_args(p)
    p.add_argument("--workers", type=int, default=6)
    p.add_argument("--confirm-human-milestone", action="store_true")
    p.add_argument("--note", default="")

    p = add("verify", cmd_verify, "check protected-file hashes")
    p.add_argument("--update", action="store_true")
    p.add_argument("--human", action="store_true")

    p = add("optimize-s1", cmd_optimize, "Optuna study over the v7 constants")
    p.add_argument("--trials", type=int, default=10)
    p.add_argument("--time-budget-min", type=float, default=None)
    p.add_argument("--workers", type=int, default=6)
    p.add_argument("--seed", type=int, default=0)

    p = add("ledger", cmd_ledger, "show the last ledger rows")
    p.add_argument("--last", type=int, default=20)

    args = parser.parse_args(argv)
    try:
        return args.fn(args)
    except (mf.ManifestError, export.ExportError, gate.GateError, sealed.SealedError,
            integrity.IntegrityError) as err:
        print(f"error: {err}", file=sys.stderr)
        return 2
