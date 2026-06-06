"""Before/after metric summaries for pipeline reporting.

CGM metrics reuse the canonical MAGE definition from
``skills/cgm_realism/metrics.py`` and the ADA/Battelino consensus thresholds
so the numbers are directly comparable to the cohort priors the LLM agent
uses. Non-CGM channels fall back to generic descriptive statistics.
"""

from __future__ import annotations

from typing import Any

import numpy as np

from agents.post_processor.skills.cgm_realism.metrics import mage as _mage

# ADA / Battelino et al. 2019 consensus thresholds (mg/dL).
_TIR_LOW, _TIR_HIGH = 70.0, 180.0
_TBR2 = 54.0
_TAR2 = 250.0


def _basic_stats(arr: np.ndarray) -> dict[str, float]:
    finite = arr[np.isfinite(arr)]
    if finite.size == 0:
        return {"n": 0}
    return {
        "n": int(finite.size),
        "mean": round(float(np.mean(finite)), 4),
        "sd": round(float(np.std(finite)), 4),
        "min": round(float(np.min(finite)), 4),
        "max": round(float(np.max(finite)), 4),
    }


def cgm_metric_summary(arr: np.ndarray) -> dict[str, Any]:
    """Glycemic-control metrics for a 1-D CGM trace in mg/dL."""
    finite = np.asarray(arr, dtype=float)
    finite = finite[np.isfinite(finite)]
    if finite.size == 0:
        return {"n": 0}
    mean = float(np.mean(finite))
    sd = float(np.std(finite))
    mage_val = _mage(finite)
    return {
        "n": int(finite.size),
        "mean_mgdl": round(mean, 2),
        "sd_mgdl": round(sd, 2),
        "cv_pct": round(sd / mean * 100, 2) if mean > 0 else None,
        "tir_pct": round(float(np.mean((finite >= _TIR_LOW) & (finite <= _TIR_HIGH)) * 100), 2),
        "tbr1_pct": round(float(np.mean(finite < _TIR_LOW) * 100), 2),
        "tbr2_pct": round(float(np.mean(finite < _TBR2) * 100), 2),
        "tar1_pct": round(float(np.mean(finite > _TIR_HIGH) * 100), 2),
        "tar2_pct": round(float(np.mean(finite > _TAR2) * 100), 2),
        "gmi_pct": round(3.31 + 0.02392 * mean, 2),
        "mage_mgdl": round(float(mage_val), 2) if np.isfinite(mage_val) else None,
        "range": [round(float(np.min(finite)), 2), round(float(np.max(finite)), 2)],
    }


def summarize(arr: np.ndarray, signal_type: str) -> dict[str, Any]:
    """Dispatch to a signal-type-appropriate metric summary."""
    if signal_type == "cgm":
        return cgm_metric_summary(arr)
    return _basic_stats(np.asarray(arr, dtype=float))
