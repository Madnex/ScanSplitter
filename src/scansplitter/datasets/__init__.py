"""Dataset management: catalog, imports, pre-labeling, split rules and manifest export.

Spec: ``docs/specs/dataset-management.md``. Developer-only surface, gated by
``SCANSPLITTER_DATASETS=1`` and local mode (see ``is_enabled``).
"""

from __future__ import annotations

import os

_ENABLED_VALUES = {"1", "true", "yes", "on"}


def is_enabled() -> bool:
    """Whether the opt-in dataset-management surface is enabled."""
    return os.environ.get("SCANSPLITTER_DATASETS", "").strip().lower() in _ENABLED_VALUES
