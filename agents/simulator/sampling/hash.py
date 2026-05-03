"""Canonical hashing for parameter dicts.

Used by:

* Stage 5 ``prune_local`` to deduplicate within the candidate pool.
* Stage 5 ``prune_local`` to compare against historical param_history records.
* Stage 7 post-revise gate to detect reviser-induced collisions.

Rules:

* Dict key order does NOT affect the hash (we sort keys recursively).
* List order DOES affect the hash (sequences are semantically meaningful —
  a pose sequence ``[default, flex, default]`` is not the same as
  ``[default, default, flex]``).
* Floats are rounded to 6 decimals to paper over floating-point drift
  without collapsing genuinely different samples.
"""

from __future__ import annotations

import hashlib
import json
from typing import Any


_FLOAT_ROUND_DECIMALS = 6


def _canonicalize(value: Any) -> Any:
    """Recursively produce a canonical, JSON-stable representation."""
    if isinstance(value, dict):
        return {k: _canonicalize(value[k]) for k in sorted(value.keys(), key=str)}
    if isinstance(value, list):
        return [_canonicalize(v) for v in value]
    if isinstance(value, tuple):
        return [_canonicalize(v) for v in value]
    if isinstance(value, float):
        # Avoid -0.0 / 0.0 mismatch and trim float noise.
        return round(value, _FLOAT_ROUND_DECIMALS) + 0.0
    if isinstance(value, bool):
        return value  # must come before int — bool is int in Python
    if isinstance(value, int):
        return value
    if value is None:
        return None
    return str(value)


def canonical_json(params: dict[str, Any]) -> str:
    """Return the canonical JSON string for a param dict."""
    canon = _canonicalize(params)
    return json.dumps(canon, sort_keys=True, separators=(",", ":"), default=str)


def params_hash(params: dict[str, Any]) -> str:
    """SHA-256 of the canonical JSON. 64-char hex string."""
    return hashlib.sha256(canonical_json(params).encode("utf-8")).hexdigest()
