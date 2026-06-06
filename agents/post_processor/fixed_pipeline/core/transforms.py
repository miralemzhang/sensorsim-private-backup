"""Thin adapters over the literature-grounded signal-modifier transforms.

The actual math lives in
``agents/post_processor/agent/tools/signal_modifier.py`` (Vettoretti AR(2)
CGM noise, FreeStyle Libre-H calibration drift, interstitial sensor lag,
dawn phenomenon, Ornstein-Uhlenbeck baseline drift, etc.). We deliberately
do NOT re-implement any of it here — the fixed pipeline reuses those exact
functions so the deterministic flow and the LLM-driven agent stay on a
single, citable source of truth.

Every adapter is normalized to one canonical signature so the pipeline
engine can call them uniformly::

    func(arr, fs, rng, params, store) -> np.ndarray

* ``arr``    – 1-D signal array (the channel being modified)
* ``fs``     – sampling rate in Hz (resolved from store metadata/time axis)
* ``rng``    – a seeded ``numpy.random.Generator`` (determinism lives here)
* ``params`` – per-step keyword parameters (see each underlying docstring)
* ``store``  – the full data store (needed by time-of-day-aware transforms
               such as circadian / dawn, which read ``store['time']``)

Each adapter keeps a reference to the upstream function and a one-line
provenance note so the recipe and the report can cite where the model
comes from.
"""

from __future__ import annotations

from typing import Any, Callable

import numpy as np

from agents.post_processor.agent.tools.signal_modifier import (
    AddMotionArtifactTool,
    AddSensorNoiseTool,
    AddSignalDriftTool,
    ModifySignalDynamicsTool,
    _get_fs,
    _physiologically_clip,
    physiological_warnings,
)

# Canonical transform signature used throughout the fixed pipeline.
Transform = Callable[[np.ndarray, float, np.random.Generator, dict, dict], np.ndarray]

# Re-export the shared helpers so engine modules import everything from one
# place and never reach into the agent internals directly.
get_fs = _get_fs
physiological_clip = _physiologically_clip
__all__ = [
    "Transform",
    "get_fs",
    "physiological_clip",
    "physiological_warnings",
    "TRANSFORMS",
    "PROVENANCE",
]


# ── Sensor noise (AddSensorNoiseTool) ────────────────────────────────

def ar_cgm(arr, fs, rng, params, store):
    return AddSensorNoiseTool._ar_cgm(arr, params.get("snr_db"), rng, fs, params)


def gaussian(arr, fs, rng, params, store):
    return AddSensorNoiseTool._gaussian(arr, params.get("snr_db"), rng, fs, params)


def quantization(arr, fs, rng, params, store):
    return AddSensorNoiseTool._quantization(arr, None, rng, fs, params)


# ── Drift / calibration (AddSignalDriftTool) ─────────────────────────

def calibration_drift_cgm(arr, fs, rng, params, store):
    return AddSignalDriftTool._calibration_drift_cgm(arr, fs, rng, params, store)


def sensitivity_drift(arr, fs, rng, params, store):
    return AddSignalDriftTool._sensitivity_drift(arr, fs, rng, params, store)


def sensor_lag(arr, fs, rng, params, store):
    return AddSignalDriftTool._sensor_lag(arr, fs, rng, params, store)


def gain_offset(arr, fs, rng, params, store):
    return AddSignalDriftTool._gain_offset(arr, fs, rng, params, store)


# ── Dynamics (ModifySignalDynamicsTool) ──────────────────────────────

def add_circadian(arr, fs, rng, params, store):
    # _add_circadian dispatches on params['signal_type']; the recipe sets it.
    p = {"signal_type": "cgm", **params}
    return ModifySignalDynamicsTool._add_circadian(arr, fs, rng, p, store)


def add_dawn_phenomenon(arr, fs, rng, params, store):
    return ModifySignalDynamicsTool._add_dawn_phenomenon(arr, fs, rng, params, store)


def add_baseline_drift(arr, fs, rng, params, store):
    return ModifySignalDynamicsTool._add_baseline_drift(arr, fs, rng, params, store)


def adjust_response_time(arr, fs, rng, params, store):
    return ModifySignalDynamicsTool._adjust_response_time(arr, fs, rng, params, store)


# Name → callable registry. Engine recipes reference transforms by name so a
# recipe stays a plain declarative list (and is JSON-dumpable for the report).
TRANSFORMS: dict[str, Transform] = {
    "ar_cgm": ar_cgm,
    "gaussian": gaussian,
    "quantization": quantization,
    "calibration_drift_cgm": calibration_drift_cgm,
    "sensitivity_drift": sensitivity_drift,
    "sensor_lag": sensor_lag,
    "gain_offset": gain_offset,
    "add_circadian": add_circadian,
    "add_dawn_phenomenon": add_dawn_phenomenon,
    "add_baseline_drift": add_baseline_drift,
    "adjust_response_time": adjust_response_time,
}

# One-line literature / model provenance per transform, surfaced in reports.
PROVENANCE: dict[str, str] = {
    "ar_cgm": "Vettoretti et al. 2019, Sensors 19(23):5320 — AR(2) CGM sensor noise (Dexcom G6 fit, 5-min grid).",
    "gaussian": "Generic additive white Gaussian noise at target SNR.",
    "quantization": "ADC quantization to a fixed display step (e.g. 1 mg/dL).",
    "calibration_drift_cgm": "Static gain/offset a0*IG+b0; a0/b0 sampled from Shanghai FreeStyle Libre-H priors (fallback Vettoretti Dexcom G6 medians).",
    "sensitivity_drift": "Linear gain ramp over sensor lifetime (multi-day wear gain decay).",
    "sensor_lag": "First-order interstitial transport delay, tau=3.78 min (Vettoretti 2019).",
    "gain_offset": "Generic constant affine a*x+b (manual rescale / DC shift).",
    "add_circadian": "24h cosinor overlay (time-biology standard model).",
    "add_dawn_phenomenon": "Pre-waking 20-50 mg/dL cortisol/GH-driven glucose rise (T1DM dawn phenomenon).",
    "add_baseline_drift": "Ornstein-Uhlenbeck slow baseline wander (~20 mg/dL SD, tau~3h) — phenomenological.",
    "adjust_response_time": "Generic first-order low-pass smoothing (phenomenological).",
}


def resolve_transform(name: str) -> Transform:
    """Return the transform callable for *name*, or raise a clear error."""
    try:
        return TRANSFORMS[name]
    except KeyError:
        raise KeyError(
            f"Unknown transform {name!r}. Available: {sorted(TRANSFORMS)}"
        ) from None
