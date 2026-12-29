"""Run only the synthetic guard, with a content-specific cache identifier."""

import argparse
import hashlib
import json
from pathlib import Path

from benchmarks.hillclimb import evaluator, guard


def check(run):
    digest = hashlib.sha256()
    for path in [*sorted(Path(__file__).parent.glob("*.py")), run / "encoder.pt", run / "full.pt"]:
        digest.update(path.read_bytes())
    candidate = evaluator.Candidate(
        "benchmarks.v8.candidate:detect",
        {"directory": str(run.resolve()), "version": digest.hexdigest()},
    )
    result = guard.synthetic_drop(candidate, evaluator.Candidate(), workers=1)
    (run / "guard.json").write_text(json.dumps(result, indent=2) + "\n")
    print(result)


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("run", type=Path)
    check(p.parse_args().run)
