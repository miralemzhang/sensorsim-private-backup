"""Per-channel metric helpers for VitalDB-derived priors and runtime
analysis of HR / BP / SpO2 / RR / TV / Temperature channels.

These are 1-Hz numerics-style channels (NOT waveforms — that's ECG's
domain). They report the underlying physiological state, so what
distinguishes "realistic" from "synthetic" is the *variability*,
*drift*, *event response*, and *artifact pattern*. Each channel has
its own characteristic signature.

All functions accept (arr: np.ndarray, fs: float) and return a flat
``{metric: float}`` dict. Missing / undefined metrics are simply
omitted.
"""
from __future__ import annotations

import numpy as np
from scipy import signal as _scipy_signal


def _safe(arr: np.ndarray) -> np.ndarray:
    """Return finite-only slice; strip NaN/Inf."""
    arr = np.asarray(arr, dtype=float)
    return arr[np.isfinite(arr)]


# ── Heart-rate channel (scalar bpm, ~1 Hz numerics) ──────────────────


def compute_hr_metrics(arr: np.ndarray, fs: float) -> dict[str, float]:
    """HR variability + drift summary metrics."""
    finite = _safe(arr)
    if finite.size < 16:
        return {}
    out: dict[str, float] = {
        "hr_mean_bpm":  float(np.mean(finite)),
        "hr_median_bpm": float(np.median(finite)),
        "hr_min_bpm":   float(finite.min()),
        "hr_max_bpm":   float(finite.max()),
        "hr_sd_bpm":    float(np.std(finite)),
        "hr_cv_pct":    float(np.std(finite) / np.mean(finite) * 100) if np.mean(finite) > 0 else float("nan"),
    }
    # Successive-difference variability — picks up beat-to-beat fluctuation
    diffs = np.diff(finite)
    if diffs.size > 1:
        out["hr_rmssd_bpm"] = float(np.sqrt(np.mean(diffs ** 2)))
        out["hr_pNN5_pct"] = float(100 * np.mean(np.abs(diffs) > 5))
    # Range of motion over ~1 minute window — captures slow autonomic drift
    if finite.size >= int(fs * 60):
        win = int(fs * 60)
        windowed_means = np.array([
            np.mean(finite[i:i+win]) for i in range(0, finite.size - win + 1, win)
        ])
        if windowed_means.size > 1:
            out["hr_minute_drift_sd_bpm"] = float(np.std(windowed_means))
    return out


# ── Blood pressure channels (scalar mmHg, ~1 Hz) ─────────────────────


def compute_bp_metrics(arr: np.ndarray, fs: float, *, label: str = "sbp") -> dict[str, float]:
    """Beat-to-beat variability for SBP or DBP. ``label`` ∈ {sbp, dbp}."""
    finite = _safe(arr)
    if finite.size < 16:
        return {}
    out: dict[str, float] = {
        f"{label}_mean_mmhg":    float(np.mean(finite)),
        f"{label}_median_mmhg":  float(np.median(finite)),
        f"{label}_min_mmhg":     float(finite.min()),
        f"{label}_max_mmhg":     float(finite.max()),
        f"{label}_sd_mmhg":      float(np.std(finite)),
    }
    diffs = np.diff(finite)
    if diffs.size > 1:
        out[f"{label}_rmssd_mmhg"] = float(np.sqrt(np.mean(diffs ** 2)))
    # Mayer-wave power proxy: variance in 0.05-0.15 Hz band (use Welch)
    if finite.size >= int(fs * 60) and fs > 0.3:
        try:
            nperseg = int(min(finite.size, fs * 60))
            f, psd = _scipy_signal.welch(finite, fs=fs, nperseg=nperseg)
            mask = (f >= 0.05) & (f <= 0.15)
            if mask.any():
                power = float(np.trapz(psd[mask], f[mask]))
                out[f"{label}_mayer_power_mmhg2"] = power
        except Exception:
            pass
    return out


# ── SpO2 (scalar %) ──────────────────────────────────────────────────


def compute_spo2_metrics(arr: np.ndarray, fs: float) -> dict[str, float]:
    """Saturation distribution + dropout (ODI) metrics."""
    finite = _safe(arr)
    # VitalDB stores SpO2 as 0-100 %; Pulse stores as 0-1 fraction.
    # Detect: if max <= 1.0, it's fractional → multiply by 100.
    if finite.size > 0 and finite.max() <= 1.5:
        finite = finite * 100.0
    if finite.size < 16:
        return {}
    out: dict[str, float] = {
        "spo2_mean_pct":   float(np.mean(finite)),
        "spo2_median_pct": float(np.median(finite)),
        "spo2_min_pct":    float(finite.min()),
        "spo2_sd_pct":     float(np.std(finite)),
        "spo2_below_94_pct": float(100 * np.mean(finite < 94)),  # mild desat
        "spo2_below_88_pct": float(100 * np.mean(finite < 88)),  # significant
    }
    # ODI = Oxygen Desaturation Index — events with ≥3% drop / hour.
    # Approximate: count negative excursions ≥ 3% from local 30-s mean.
    if finite.size >= int(fs * 60):
        win = max(1, int(fs * 30))
        rolling = np.convolve(finite, np.ones(win)/win, mode="same")
        excursion = rolling - finite
        n_events = int(np.sum(np.diff((excursion >= 3).astype(int)) == 1))
        duration_h = finite.size / fs / 3600.0
        if duration_h > 0:
            out["spo2_odi_per_hour"] = float(n_events / duration_h)
    return out


# ── Respiration rate (breaths/min) ───────────────────────────────────


def compute_rr_metrics(arr: np.ndarray, fs: float) -> dict[str, float]:
    """Respiration-rate distribution + breath-to-breath variability."""
    finite = _safe(arr)
    if finite.size < 16:
        return {}
    out: dict[str, float] = {
        "rr_mean_bpm":   float(np.mean(finite)),
        "rr_median_bpm": float(np.median(finite)),
        "rr_min_bpm":    float(finite.min()),
        "rr_max_bpm":    float(finite.max()),
        "rr_sd_bpm":     float(np.std(finite)),
        "rr_cv_pct":     float(np.std(finite) / np.mean(finite) * 100) if np.mean(finite) > 0 else float("nan"),
    }
    return out


# ── Tidal volume (mL) ────────────────────────────────────────────────


def compute_tv_metrics(arr: np.ndarray, fs: float) -> dict[str, float]:
    """Per-breath tidal volume statistics."""
    finite = _safe(arr)
    if finite.size < 16:
        return {}
    out: dict[str, float] = {
        "tv_mean_ml":   float(np.mean(finite)),
        "tv_median_ml": float(np.median(finite)),
        "tv_min_ml":    float(finite.min()),
        "tv_max_ml":    float(finite.max()),
        "tv_sd_ml":     float(np.std(finite)),
        "tv_cv_pct":    float(np.std(finite) / np.mean(finite) * 100) if np.mean(finite) > 0 else float("nan"),
    }
    # Sigh-frequency proxy: count breaths with TV > 1.5x median
    median = np.median(finite)
    if median > 0:
        sigh_rate = int(np.sum(finite > 1.5 * median))
        duration_h = finite.size / fs / 3600.0
        if duration_h > 0:
            out["tv_sigh_per_hour"] = float(sigh_rate / duration_h)
    return out


# ── Core temperature (°C) ────────────────────────────────────────────


def compute_temp_metrics(arr: np.ndarray, fs: float) -> dict[str, float]:
    """Core-temperature distribution + drift."""
    finite = _safe(arr)
    if finite.size < 16:
        return {}
    out: dict[str, float] = {
        "temp_mean_c":   float(np.mean(finite)),
        "temp_median_c": float(np.median(finite)),
        "temp_min_c":    float(finite.min()),
        "temp_max_c":    float(finite.max()),
        "temp_sd_c":     float(np.std(finite)),
    }
    # Drift over the case (max-min over 30-min windows)
    if finite.size >= int(fs * 1800) and fs > 0:
        win = int(fs * 1800)  # 30 min
        means = np.array([
            np.mean(finite[i:i+win]) for i in range(0, finite.size - win + 1, win)
        ])
        if means.size > 1:
            out["temp_drift_range_c"] = float(np.ptp(means))
    return out


# ── Public dispatch ──────────────────────────────────────────────────

# Map signal_type → (metric-fn, channel-key for cohort priors)
COMPUTERS = {
    "heart_rate":      compute_hr_metrics,
    "blood_pressure":  None,  # use compute_bp_metrics with explicit label
    "spo2":            compute_spo2_metrics,
    "respiration":     compute_rr_metrics,
    "tidal_volume":    compute_tv_metrics,
    "temperature":     compute_temp_metrics,
}


def compute_metrics_for(signal_type: str, arr: np.ndarray, fs: float,
                        *, bp_label: str = "sbp") -> dict[str, float]:
    """Dispatch by signal_type and return the metric dict."""
    fn = COMPUTERS.get(signal_type)
    if fn is not None:
        return fn(arr, fs)
    if signal_type == "blood_pressure":
        return compute_bp_metrics(arr, fs, label=bp_label)
    return {}


# Per-channel metric label mapping for downstream display
# Trimmed to the metrics that are *valid* given Pulse's 50 Hz / typical
# 30-180 s window. Three classes excluded:
#   - Redundant variability variants (CV given SD, RMSSD given SD, pNN5
#     given SD all carry roughly the same information for flagging
#     purposes — one signal per channel is enough)
#   - Metrics that demand multi-hour data and produce wildly noisy
#     estimates on short Pulse runs: `spo2_odi_per_hour`,
#     `tv_sigh_per_hour`
#   - `sbp_mayer_power_mmhg2`: Pulse's cardiovascular model has no
#     baroreflex resonance loop, so the 0.1 Hz Mayer band is empty
#     regardless of injected variability — the metric would
#     systematically flag OUT-OF-BAND for an unfixable reason
#
# What remains:
#   - One mean per channel (always valid)
#   - One SD per channel — these *intentionally* flag low on raw Pulse
#     (deterministic engine output) so the diagnostician knows to apply
#     `add_hrv` / `add_bpv` / `add_brv` etc.
#   - SpO2's threshold-crossing helpers (min, below_94_pct)
#   - HR minute-drift and temperature drift_range, both of which
#     self-gate at adequate window durations
METRIC_LABELS: dict[str, list[tuple[str, str]]] = {
    "heart_rate": [
        ("hr_mean_bpm",            "HR mean (bpm)"),
        ("hr_sd_bpm",              "HR SD (bpm)"),
    ],
    "blood_pressure_sbp": [
        ("sbp_mean_mmhg",          "SBP mean (mmHg)"),
        ("sbp_sd_mmhg",            "SBP SD (mmHg)"),
    ],
    "blood_pressure_dbp": [
        ("dbp_mean_mmhg",          "DBP mean (mmHg)"),
        ("dbp_sd_mmhg",            "DBP SD (mmHg)"),
    ],
    "spo2": [
        ("spo2_mean_pct",          "SpO2 mean (%)"),
        ("spo2_min_pct",           "SpO2 min (%)"),
        ("spo2_sd_pct",            "SpO2 SD (%)"),
        ("spo2_below_94_pct",      "% time below 94"),
    ],
    "respiration": [
        ("rr_mean_bpm",            "RR mean (breaths/min)"),
        ("rr_sd_bpm",              "RR SD (breaths/min)"),
    ],
    "tidal_volume": [
        ("tv_mean_ml",             "TV mean (mL)"),
        ("tv_sd_ml",               "TV SD (mL)"),
    ],
    "temperature": [
        ("temp_mean_c",            "Temp mean (°C)"),
        ("temp_sd_c",              "Temp SD (°C)"),
    ],
}
