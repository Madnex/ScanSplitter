"""Independent Internet Archive prelabels. Never write the protected manifest."""

import json

from benchmarks.hillclimb import cache, stats


def archive_cases(directory):
    cases = json.loads((directory / "pages.json").read_text())
    seen = set()
    for c in cases:
        path = (directory / c["image"]).resolve()
        if not path.is_relative_to(directory.resolve()) or cache.sha256_file(path) != c["id"]:
            raise ValueError("Invalid source path or checksum")
        if c["id"] in seen or not c["group"].startswith("ia:"):
            raise ValueError("Duplicate scan or missing collection id")
        seen.add(c["id"])
        c["image"] = str(path)
    return cases


def splits(original, extra):
    """For each population hold out one album fold and train on the other population."""
    if {c["group"] for c in original} & {c["group"] for c in extra}:
        raise ValueError("An album occurs in both populations")
    for name, cases, offset in [("archive", extra, len(original)), ("dev", original, 0)]:
        for fold, (_, test) in enumerate(stats.group_kfold([c["group"] for c in cases])):
            held = [i + offset for i in test]
            train = sorted(set(range(len(original) + len(extra))) - set(held))
            yield name, fold, train, held
