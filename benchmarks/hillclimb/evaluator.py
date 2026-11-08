"""Read-only candidate evaluator.

PROTECTED (see integrity.py). A candidate is a detector id plus a JSON config:
``v3`` ``v4`` ``v5`` ``v7`` (config = V7Config overrides) or ``module:function``
(config passed as keyword arguments). Predictions are cached; scans run in a
process pool.
"""

from __future__ import annotations

import os
import time
from concurrent.futures import ProcessPoolExecutor
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from . import cache as cache_mod
from . import manifest as mf
from . import metrics, paths


@dataclass(frozen=True)
class Candidate:
    detector: str = "v7"
    config: dict[str, Any] = field(default_factory=dict)

    def describe(self) -> dict[str, Any]:
        return {"detector": self.detector, "config": dict(self.config)}


def resolve_detector(candidate: Candidate):
    """Return ``fn(PIL.Image) -> list[DetectedRegion]`` for a candidate."""
    import importlib

    from scansplitter.detector import detect_photos_v3, detect_photos_v4, detect_photos_v5
    from scansplitter.detector_v7 import V7Config, detect_photos_v7

    name, config = candidate.detector, candidate.config
    if name == "v7":
        cfg = V7Config(**config)  # unknown keys raise TypeError
        return lambda image: detect_photos_v7(image, config=cfg)
    if ":" in name:
        module, function = name.split(":", 1)
        fn = getattr(importlib.import_module(module), function)
        return (lambda image: fn(image, **config)) if config else fn
    fixed = {"v3": detect_photos_v3, "v4": detect_photos_v4, "v5": detect_photos_v5}
    if name not in fixed:
        raise ValueError(f"unknown detector {name!r}")
    if config:
        raise ValueError(f"detector {name} takes no config")
    return fixed[name]


# ---- worker side -----------------------------------------------------------
_WORKER: dict[str, Any] = {}


def _limit_threads(threads: int) -> None:
    """Cap OpenCV and ONNX Runtime threads so parallel workers do not oversubscribe cores."""
    import cv2
    import onnxruntime

    from scansplitter import detector as d
    from scansplitter.models import get_mobilesam_model_paths

    cv2.setNumThreads(threads)
    options = onnxruntime.SessionOptions()
    options.intra_op_num_threads = threads
    options.inter_op_num_threads = 1
    encoder_path, decoder_path = get_mobilesam_model_paths()
    providers = ["CPUExecutionProvider"]
    d._mobilesam_encoder_session = onnxruntime.InferenceSession(
        str(encoder_path), options, providers=providers
    )
    d._mobilesam_decoder_session = onnxruntime.InferenceSession(
        str(decoder_path), options, providers=providers
    )


def _init_worker(embedding_dir: str | None, threads: int = 0) -> None:
    from PIL import Image

    Image.MAX_IMAGE_PIXELS = None
    if threads:
        _limit_threads(threads)
    if embedding_dir:
        _WORKER["encoder"] = cache_mod.install_embedding_cache(Path(embedding_dir))


def _predict(job: dict[str, Any]) -> dict[str, Any]:
    """Run (or fetch) the prediction for one image. Returns rects + runtime."""
    from PIL import Image

    Image.MAX_IMAGE_PIXELS = None
    pred_cache = cache_mod.PredictionCache(Path(job["cache_dir"])) if job["cache_dir"] else None
    key = cache_mod.prediction_key(
        job["image_sha"], job["detector"], job["config"], job["source_hash"]
    )
    if pred_cache is not None:
        hit = pred_cache.get(key)
        if hit is not None:
            return {**hit, "cached": True}
    if job["embedding_dir"] and "encoder" not in _WORKER:
        _WORKER["encoder"] = cache_mod.install_embedding_cache(Path(job["embedding_dir"]))
    encoder = _WORKER.get("encoder")
    adjust_before = encoder.adjust_seconds if encoder else 0.0
    detect = resolve_detector(Candidate(job["detector"], job["config"]))
    with Image.open(job["image"]) as handle:
        rgb = handle.convert("RGB")
    started = time.perf_counter()
    regions = detect(rgb)
    elapsed = time.perf_counter() - started
    if encoder:
        elapsed += encoder.adjust_seconds - adjust_before
    result = {
        "rects": [[*r.center, *r.size, r.angle] for r in regions],
        "runtime": elapsed,
    }
    if pred_cache is not None:
        pred_cache.put(key, result)
    return {**result, "cached": False}


# ---- public API --------------------------------------------------------------
def cache_roots(tier: str) -> tuple[Path | None, Path | None]:
    """(prediction cache dir, embedding cache dir). Only dev (agent-visible) is cached.

    Gate and sealed evaluations never persist per-scan predictions to disk.
    """
    if tier != "dev":
        return None, None
    base = paths.state_dir() / "cache"
    return base / "predictions", base / "embeddings"


def evaluate_cases(
    candidate: Candidate,
    cases: list[dict[str, Any]],
    workers: int = 4,
    pred_dir: Path | None = None,
    embedding_dir: Path | None = None,
) -> dict[str, Any]:
    """Evaluate ``candidate`` on explicit cases. Returns per-scan rows + aggregate."""
    if not cases:
        raise mf.ManifestError("no cases to evaluate")
    resolve_detector(candidate)  # fail fast on a bad candidate
    src_hash = cache_mod.source_hash(candidate.detector)
    jobs = [
        {
            "image": c["image"],
            "image_sha": cache_mod.sha256_file(Path(c["image"])),
            "detector": candidate.detector,
            "config": candidate.config,
            "source_hash": src_hash,
            "cache_dir": str(pred_dir) if pred_dir else None,
            "embedding_dir": str(embedding_dir) if embedding_dir else None,
        }
        for c in cases
    ]
    started = time.perf_counter()
    if workers <= 1:
        predictions = [_predict(j) for j in jobs]
    else:
        with ProcessPoolExecutor(
            max_workers=min(workers, len(jobs)),
            initializer=_init_worker,
            initargs=(
                str(embedding_dir) if embedding_dir else None,
                max(1, (os.cpu_count() or 2) // min(workers, len(jobs))),
            ),
        ) as pool:
            predictions = list(pool.map(_predict, jobs))
    wall = time.perf_counter() - started
    rows = [
        metrics.public_row(case, metrics.score_scan(case["rectangles"], pred["rects"]),
                           pred["runtime"])
        for case, pred in zip(cases, predictions, strict=True)
    ]
    return {
        "candidate": candidate.describe(),
        "rows": rows,
        "aggregate": metrics.aggregate(rows),
        "wall_seconds": wall,
        "cache_hits": sum(p["cached"] for p in predictions),
        "workers": workers,
    }


def serial_runtimes(candidate: Candidate, cases: list[dict[str, Any]]) -> list[float]:
    """Per-scan runtimes measured one scan at a time in this process.

    No prediction cache and no embedding cache: the stored encode times come from the
    contended parallel pass, so only an uncached run is an honest solo timing.

    Parallel evaluation shares memory bandwidth, so its per-scan runtimes are inflated
    (about 3x for 6 workers on 90 MP scans); the p95 runtime limit is judged on these.
    """
    from scansplitter import detector as d

    src_hash = cache_mod.source_hash(candidate.detector)
    proxy = d._mobilesam_encoder_session
    if isinstance(proxy, cache_mod._CachedEncoder):  # only when workers=1 ran in-process
        d._mobilesam_encoder_session = proxy._real
    out = []
    for case in cases:
        job = {
            "image": case["image"],
            "image_sha": "-",
            "detector": candidate.detector,
            "config": candidate.config,
            "source_hash": src_hash,
            "cache_dir": None,
            "embedding_dir": None,
        }
        out.append(_predict(job)["runtime"])
    d._mobilesam_encoder_session = proxy
    return out


def evaluate_tier(
    candidate: Candidate,
    tier: str,
    workers: int = 4,
    manifest_file: Path | None = None,
    use_cache: bool = True,
) -> dict[str, Any]:
    manifest = mf.load(manifest_file)
    cases = mf.cases_for_tier(manifest, tier)
    if not cases:
        raise mf.ManifestError(f"tier {tier!r} is empty: add cases with export-project first")
    pred_dir, emb_dir = cache_roots(tier) if use_cache else (None, None)
    result = evaluate_cases(candidate, cases, workers, pred_dir, emb_dir)
    result["tier"] = tier
    result["assignment_sha256"] = manifest["assignment_sha256"]
    return result


def strip_private(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [{k: v for k, v in r.items() if not k.startswith("_")} for r in rows]
