"""Prediction cache and MobileSAM image-embedding cache.

PROTECTED (see integrity.py).

Predictions are keyed by image sha256 + detector id + config hash + a hash of the
detector source files. The MobileSAM *encoder* output depends only on the (resized)
input image, never on the proposals or any v7 constant, so it is cached per scan
(keyed by the sha256 of the encoder input tensor) and is reused by every trial.
The encode time is stored alongside and added back to the reported runtime on a hit,
so cached evaluations still report honest per-scan runtimes.
"""

from __future__ import annotations

import hashlib
import importlib
import importlib.util
import json
import os
import tempfile
import time
from pathlib import Path
from typing import Any

import numpy as np

REPO_SRC = Path(__file__).resolve().parents[2] / "src" / "scansplitter"
DETECTOR_FILES = ("detector.py", "detector_v7.py")


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        for block in iter(lambda: handle.read(1 << 20), b""):
            digest.update(block)
    return digest.hexdigest()


def config_hash(config: dict[str, Any]) -> str:
    return hashlib.sha256(json.dumps(config, sort_keys=True).encode()).hexdigest()[:16]


def source_hash(detector: str) -> str:
    """Hash of the detector source files that can influence predictions."""
    digest = hashlib.sha256()
    files = [REPO_SRC / name for name in DETECTOR_FILES]
    if ":" in detector:
        spec = importlib.util.find_spec(detector.split(":", 1)[0])
        if spec is not None and spec.origin:
            files.append(Path(spec.origin))
    for path in files:
        digest.update(path.name.encode())
        digest.update(sha256_file(path).encode())
    return digest.hexdigest()[:16]


def prediction_key(image_sha: str, detector: str, config: dict[str, Any], src_hash: str) -> str:
    raw = f"{image_sha}|{detector}|{config_hash(config)}|{src_hash}"
    return hashlib.sha256(raw.encode()).hexdigest()


def _atomic_write(path: Path, write) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent, suffix=".tmp")
    os.close(fd)
    try:
        write(tmp)
        os.replace(tmp, path)
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)


class PredictionCache:
    def __init__(self, root: Path):
        self.root = root

    def _path(self, key: str) -> Path:
        return self.root / key[:2] / f"{key}.json"

    def get(self, key: str) -> dict[str, Any] | None:
        path = self._path(key)
        try:
            return json.loads(path.read_text())
        except (OSError, ValueError):
            return None

    def put(self, key: str, value: dict[str, Any]) -> None:
        _atomic_write(self._path(key), lambda tmp: Path(tmp).write_text(json.dumps(value)))


class _CachedEncoder:
    """Drop-in for the MobileSAM encoder ONNX session that memoises ``run``."""

    def __init__(self, real, root: Path):
        self._real = real
        self._root = root
        self.hits = 0
        self.misses = 0
        self.adjust_seconds = 0.0  # stored encode time minus time spent loading hits

    def run(self, output_names, feed):
        array = feed["input_image"]
        key = hashlib.sha256(np.ascontiguousarray(array).tobytes()).hexdigest()
        path = self._root / key[:2] / f"{key}.npz"
        started = time.perf_counter()
        try:
            with np.load(path) as data:
                embedding, encode_seconds = data["embedding"], float(data["seconds"])
            self.hits += 1
            self.adjust_seconds += encode_seconds - (time.perf_counter() - started)
            return [embedding]
        except (OSError, ValueError, KeyError):
            pass
        started = time.perf_counter()
        out = self._real.run(output_names, feed)
        seconds = time.perf_counter() - started
        self.misses += 1
        _atomic_write(
            path,
            lambda tmp: np.savez(open(tmp, "wb"), embedding=out[0], seconds=np.array(seconds)),
        )
        return out

    def __getattr__(self, name):
        return getattr(self._real, name)


def install_embedding_cache(root: Path) -> _CachedEncoder:
    """Wrap the process-wide MobileSAM encoder session with the disk cache."""
    from scansplitter import detector as d

    encoder, _ = d._get_mobilesam_sessions()
    if isinstance(encoder, _CachedEncoder):
        return encoder
    proxy = _CachedEncoder(encoder, root)
    d._mobilesam_encoder_session = proxy
    return proxy
