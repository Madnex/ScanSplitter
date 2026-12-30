"""Run only the synthetic guard, with a content-specific cache identifier."""

import argparse
import hashlib
import json
from pathlib import Path

from benchmarks.hillclimb import evaluator, guard


def check(
    run,
    boundary=None,
    enhanced_output=None,
    verifier_path=None,
    precision_directory=None,
    crop_directory=None,
):
    digest = hashlib.sha256()
    for path in [*sorted(Path(__file__).parent.glob("*.py")), run / "encoder.pt", run / "full.pt"]:
        digest.update(path.read_bytes())
    options = {}
    if boundary:
        digest.update((boundary / "edge5.pt").read_bytes())
        options.update(boundary_directory=str(boundary.resolve()), archive_filter=True)
    if enhanced_output:
        if not boundary:
            raise ValueError("Specify --boundary for page evidence")
        enhanced_output.mkdir(exist_ok=True)
        options["enhanced"] = True
    if verifier_path:
        if not enhanced_output:
            raise ValueError("Specify --enhanced-output for verification")
        digest.update(verifier_path.read_bytes())
        options["verifier_path"] = str(verifier_path.resolve())
    if precision_directory:
        if not enhanced_output:
            raise ValueError("Specify --enhanced-output for precision")
        digest.update((precision_directory / "a5.pt").read_bytes())
        options["precision_directory"] = str(precision_directory.resolve())
    if crop_directory:
        if not verifier_path:
            raise ValueError("Specify --verifier-path for crop verification")
        digest.update((crop_directory / "crop5.npy").read_bytes())
        options["crop_directory"] = str(crop_directory.resolve())
    candidate = evaluator.Candidate(
        "benchmarks.v8.candidate:detect",
        {"directory": str(run.resolve()), "version": digest.hexdigest(), **options},
    )
    result = guard.synthetic_drop(candidate, evaluator.Candidate(), workers=1)
    ((enhanced_output or boundary or run) / "guard.json").write_text(
        json.dumps(result, indent=2) + "\n"
    )
    print(result)


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("run", type=Path)
    p.add_argument("--boundary", type=Path)
    p.add_argument("--enhanced-output", type=Path)
    p.add_argument("--verifier-path", type=Path)
    p.add_argument("--precision-directory", type=Path)
    p.add_argument("--crop-directory", type=Path)
    check(**vars(p.parse_args()))
