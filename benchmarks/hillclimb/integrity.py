"""Protected-file hashes: stop an optimiser from quietly editing the judge.

PROTECTED (listed here itself). ``verify`` compares the files against
``protected_hashes.json``; gate, sealed and accept refuse to run on a mismatch.
Changing the judge deliberately requires a human: ``verify --update --human``.
"""

from __future__ import annotations

import json

from . import paths

PROTECTED = (
    "src/scansplitter/benchmark_metrics.py",
    "benchmarks/evaluate.py",
    "benchmarks/hillclimb/__init__.py",
    "benchmarks/hillclimb/__main__.py",
    "benchmarks/hillclimb/paths.py",
    "benchmarks/hillclimb/manifest.py",
    "benchmarks/hillclimb/metrics.py",
    "benchmarks/hillclimb/stats.py",
    "benchmarks/hillclimb/cache.py",
    "benchmarks/hillclimb/evaluator.py",
    "benchmarks/hillclimb/guard.py",
    "benchmarks/hillclimb/gate.py",
    "benchmarks/hillclimb/sealed.py",
    "benchmarks/hillclimb/integrity.py",
    "benchmarks/hillclimb/cli.py",
)
HASH_FILE = paths.REPO_ROOT / "benchmarks" / "hillclimb" / "protected_hashes.json"


class IntegrityError(Exception):
    pass


def compute() -> dict[str, str]:
    from .cache import sha256_file

    return {rel: sha256_file(paths.REPO_ROOT / rel) for rel in PROTECTED}


def mismatches() -> list[str]:
    """Names of protected files whose hash differs from the recorded one."""
    recorded = json.loads(HASH_FILE.read_text()) if HASH_FILE.exists() else {}
    current = compute()
    bad = [rel for rel in PROTECTED if recorded.get(rel) != current[rel]]
    bad += [rel for rel in recorded if rel not in PROTECTED]
    return bad


def require_intact() -> None:
    bad = mismatches()
    if bad:
        raise IntegrityError(
            "protected harness files changed: " + ", ".join(bad)
            + ". A human must review and run `verify --update --human`."
        )


def update() -> dict[str, str]:
    current = compute()
    HASH_FILE.write_text(json.dumps(current, indent=1, sort_keys=True) + "\n")
    return current
