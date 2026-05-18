"""Canonical ECG realism metrics shared by build_priors and signal_analysis.

Built on neurokit2 so the runtime measurements (in
``signal_analysis.InspectSignalTool._analyze_ecg``) and the offline
PTB-XL build priors (``build_priors.py``) compute exactly the same
quantities. Values are returned in physical units (ms, mV, dB, bpm).

Pulse Engine outputs Lead III at 50 Hz, well below the cadence
neurokit2's wavelet delineation needs to localize Q/T onsets. At low
fs we degrade gracefully: HR / SDNN / RMSSD / RR-CV stay valid down
to ~10 Hz (peak detection only), QRS / QT / PR / T-amplitude return
NaN below ~125 Hz, and SNR / baseline-wander / powerline are
computed at any fs since they are amplitude/PSD ratios.
"""

from __future__ import annotations

import logging
import warnings
from typing import Any

import numpy as np
import pandas as pd
from scipy import signal as _scipy_signal

logger = logging.getLogger(__name__)


# Minimum sampling rate at which wavelet delineation gives usable Q/T
# onsets/offsets. Below this we still compute HR + HRV (peak-only) but
# return NaN for QRS / QT / PR / T-amplitude. 100 Hz matches PTB-XL's
# 'records100' tier and was empirically validated against ecg_simulate.
_MIN_FS_FOR_DELINEATION_HZ = 100.0

# Bandwidths (one-sided half-width around the centre frequency) used for
# narrowband PSD integration of the powerline carriers.
_POWERLINE_BAND_HZ = 1.0


def _nk_clean(arr: np.ndarray, fs: float) -> np.ndarray | None:
    """Run ``nk.ecg_clean`` and return the cleaned trace (or None on error).

    Neurokit logs aggressively at WARNING/INFO; we keep its output but
    swallow errors so a single bad strip does not abort the whole build.
    """
    try:
        import neurokit2 as nk
    except ImportError:
        logger.exception("neurokit2 not installed")
        return None
    try:
        return np.asarray(nk.ecg_clean(arr, sampling_rate=fs), dtype=float)
    except Exception:
        logger.exception("nk.ecg_clean failed (n=%d, fs=%.1f)", arr.size, fs)
        return None


def _findpeaks_indices(cleaned: np.ndarray, fs: float) -> np.ndarray:
    """Return R-peak sample indices via neurokit2; empty array on failure."""
    try:
        import neurokit2 as nk
    except ImportError:
        return np.array([], dtype=int)
    try:
        peaks = nk.ecg_findpeaks(cleaned, sampling_rate=fs)
        idx = peaks.get("ECG_R_Peaks") if isinstance(peaks, dict) else peaks["ECG_R_Peaks"]
        return np.asarray(idx, dtype=int)
    except Exception:
        logger.debug("nk.ecg_findpeaks failed", exc_info=True)
        return np.array([], dtype=int)


def _hrv_time(rpeak_idx: np.ndarray, fs: float) -> dict[str, float]:
    """Time-domain HRV via neurokit2 (SDNN / RMSSD / mean RR / RR-CV).

    Returns ``{}`` if fewer than 4 R-peaks (HRV undefined).
    """
    if rpeak_idx.size < 4:
        return {}
    try:
        import neurokit2 as nk
    except ImportError:
        return {}
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")
            df = nk.hrv_time(
                {"ECG_R_Peaks": rpeak_idx}, sampling_rate=fs, show=False,
            )
    except Exception:
        logger.debug("nk.hrv_time failed", exc_info=True)
        return {}
    out: dict[str, float] = {}
    if isinstance(df, pd.DataFrame) and not df.empty:
        row = df.iloc[0].to_dict()
        # Map nk column names to our schema
        if "HRV_SDNN" in row:
            out["sdnn_ms"] = float(row["HRV_SDNN"])
        if "HRV_RMSSD" in row:
            out["rmssd_ms"] = float(row["HRV_RMSSD"])
        if "HRV_MeanNN" in row:
            out["mean_rr_ms"] = float(row["HRV_MeanNN"])
        if "HRV_CVNN" in row:
            # HRV_CVNN is fractional; convert to %
            out["rr_cv_pct"] = float(row["HRV_CVNN"]) * 100.0
    return {k: v for k, v in out.items() if isinstance(v, (int, float)) and np.isfinite(v)}


def _delineate(
    cleaned: np.ndarray,
    rpeak_idx: np.ndarray,
    fs: float,
) -> dict[str, np.ndarray]:
    """Run ``nk.ecg_delineate`` (DWT method) for Q/S/T onsets and offsets.

    Returns a dict of arrays keyed by the neurokit2 column names. Empty
    dict at low fs or on failure.
    """
    if fs < _MIN_FS_FOR_DELINEATION_HZ or rpeak_idx.size < 4:
        return {}
    try:
        import neurokit2 as nk
    except ImportError:
        return {}
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")
            _, info = nk.ecg_delineate(
                cleaned, rpeaks=rpeak_idx, sampling_rate=fs,
                method="dwt", show=False,
            )
    except Exception:
        logger.debug("nk.ecg_delineate failed", exc_info=True)
        return {}
    # info is a dict of lists/arrays of indices; some entries may be NaN
    out: dict[str, np.ndarray] = {}
    if isinstance(info, dict):
        for k, v in info.items():
            try:
                arr = np.asarray(v, dtype=float)
            except Exception:
                continue
            out[k] = arr
    return out


def _intervals_from_delineation(
    delin: dict[str, np.ndarray],
    rpeak_idx: np.ndarray,
    cleaned: np.ndarray,
    fs: float,
) -> dict[str, float]:
    """Derive QRS / QT / PR durations and T-amplitude from delineation indices."""
    out: dict[str, float] = {}
    if not delin or fs <= 0:
        return out

    def _pairwise_diff_ms(a: str, b: str) -> float | None:
        """Median (b - a) across beats, in ms; ignore NaN."""
        if a not in delin or b not in delin:
            return None
        ai = delin[a]
        bi = delin[b]
        if ai.size == 0 or bi.size == 0:
            return None
        n = min(ai.size, bi.size)
        diff = bi[:n] - ai[:n]
        diff = diff[np.isfinite(diff)]
        if diff.size == 0:
            return None
        return float(np.median(diff)) * 1000.0 / fs

    qrs = _pairwise_diff_ms("ECG_R_Onsets", "ECG_R_Offsets")
    if qrs is not None and 30.0 <= qrs <= 250.0:
        out["qrs_duration_ms"] = qrs

    qt = _pairwise_diff_ms("ECG_R_Onsets", "ECG_T_Offsets")
    if qt is not None and 200.0 <= qt <= 700.0:
        out["qt_interval_ms"] = qt
        # Bazett correction needs RR interval in seconds
        if rpeak_idx.size >= 2:
            rr_s = float(np.median(np.diff(rpeak_idx))) / fs
            if rr_s > 0:
                out["qtc_bazett_ms"] = qt / np.sqrt(rr_s)

    pr = _pairwise_diff_ms("ECG_P_Onsets", "ECG_R_Onsets")
    if pr is not None and 80.0 <= pr <= 350.0:
        out["pr_interval_ms"] = pr

    # T-wave amplitude: voltage at T-peak relative to local isoelectric.
    t_peaks = delin.get("ECG_T_Peaks")
    r_onsets = delin.get("ECG_R_Onsets")
    if t_peaks is not None and r_onsets is not None and t_peaks.size > 0:
        amps: list[float] = []
        for tp, ro in zip(t_peaks, r_onsets):
            if not (np.isfinite(tp) and np.isfinite(ro)):
                continue
            ti, oi = int(tp), int(ro)
            if 0 <= ti < cleaned.size and 0 <= oi < cleaned.size:
                amps.append(float(cleaned[ti] - cleaned[oi]))
        if amps:
            out["t_amplitude_mv"] = float(np.median(amps))

    return out


def _r_amplitude(cleaned: np.ndarray, rpeak_idx: np.ndarray) -> float:
    """Median R-peak amplitude (mV) above the per-beat 200-ms pre-baseline."""
    if rpeak_idx.size == 0 or cleaned.size == 0:
        return float("nan")
    amps: list[float] = []
    for ri in rpeak_idx:
        if 0 <= ri < cleaned.size:
            lo = max(0, ri - 50)  # crude pre-baseline window (~50 samples)
            base = float(np.median(cleaned[lo:ri])) if ri > lo else 0.0
            amps.append(float(cleaned[ri] - base))
    return float(np.median(amps)) if amps else float("nan")


def _baseline_wander_pp(arr: np.ndarray, fs: float) -> float:
    """Peak-to-peak amplitude (mV) of the <0.5 Hz lowpass component."""
    if arr.size < int(fs * 4) or fs <= 1.0:
        return float("nan")
    nyq = fs / 2.0
    cutoff = 0.5 / nyq
    if not 0.0 < cutoff < 1.0:
        return float("nan")
    try:
        b, a = _scipy_signal.butter(2, cutoff, btype="lowpass")
        wander = _scipy_signal.filtfilt(b, a, arr)
    except Exception:
        return float("nan")
    return float(np.ptp(wander))


def _powerline_rms(arr: np.ndarray, fs: float, centre_hz: float) -> float:
    """RMS amplitude (mV) inside ``[centre_hz - bw, centre_hz + bw]``.

    Uses Welch PSD then trapezoidal integration; returns NaN when the
    band is outside the Nyquist window or when the signal is too short.
    """
    if fs <= 2 * centre_hz or arr.size < int(fs * 4):
        return float("nan")
    try:
        nperseg = int(min(arr.size, fs * 4))
        freqs, psd = _scipy_signal.welch(arr, fs=fs, nperseg=nperseg)
    except Exception:
        return float("nan")
    lo = centre_hz - _POWERLINE_BAND_HZ
    hi = centre_hz + _POWERLINE_BAND_HZ
    mask = (freqs >= lo) & (freqs <= hi)
    if not mask.any():
        return float("nan")
    power = float(np.trapz(psd[mask], freqs[mask]))
    return float(np.sqrt(max(power, 0.0)))


def _snr_db(cleaned: np.ndarray, rpeak_idx: np.ndarray, fs: float) -> float:
    """Heuristic SNR (dB): QRS-window energy ÷ between-beat energy.

    Uses ±60 ms windows around each R-peak as 'signal'; everything else
    is 'noise'. Cheaper and more robust than nk.ecg_quality at low fs.
    """
    if rpeak_idx.size < 4 or cleaned.size == 0 or fs <= 0:
        return float("nan")
    win = max(1, int(0.06 * fs))
    sig_mask = np.zeros(cleaned.size, dtype=bool)
    for ri in rpeak_idx:
        lo = max(0, int(ri) - win)
        hi = min(cleaned.size, int(ri) + win + 1)
        sig_mask[lo:hi] = True
    sig = cleaned[sig_mask]
    noise = cleaned[~sig_mask]
    if sig.size == 0 or noise.size == 0:
        return float("nan")
    p_sig = float(np.mean(sig ** 2))
    p_noise = float(np.mean(noise ** 2))
    if p_noise <= 0 or p_sig <= 0:
        return float("nan")
    return float(10.0 * np.log10(p_sig / p_noise))


def compute_ecg_metrics(arr: np.ndarray, fs: float) -> dict[str, float]:
    """Compute the full ECG metrics dict for one Lead III strip.

    Returns a flat ``{metric_name: float}`` mapping. Metrics that are
    not derivable at the given sampling rate or fail their internal
    validation are simply omitted (no NaN entries clutter the output).
    """
    arr = np.asarray(arr, dtype=float)
    arr = arr[np.isfinite(arr)]
    if arr.size < 8 or fs <= 0:
        return {}

    cleaned = _nk_clean(arr, fs)
    if cleaned is None:
        cleaned = arr  # fall back to raw — peak detection still tries

    rpeaks = _findpeaks_indices(cleaned, fs)
    out: dict[str, float] = {}

    if rpeaks.size >= 2:
        rr_samples = np.diff(rpeaks)
        median_rr_s = float(np.median(rr_samples)) / fs if fs > 0 else 0.0
        if median_rr_s > 0:
            out["hr_bpm"] = 60.0 / median_rr_s

    out.update(_hrv_time(rpeaks, fs))
    delin = _delineate(cleaned, rpeaks, fs)
    out.update(_intervals_from_delineation(delin, rpeaks, cleaned, fs))

    r_amp = _r_amplitude(cleaned, rpeaks)
    if np.isfinite(r_amp):
        out["r_amplitude_mv"] = r_amp

    bw = _baseline_wander_pp(arr, fs)
    if np.isfinite(bw):
        out["baseline_wander_mv_pp"] = bw

    pl50 = _powerline_rms(arr, fs, 50.0)
    if np.isfinite(pl50):
        out["powerline_50hz_mv_rms"] = pl50
    pl60 = _powerline_rms(arr, fs, 60.0)
    if np.isfinite(pl60):
        out["powerline_60hz_mv_rms"] = pl60

    snr = _snr_db(cleaned, rpeaks, fs)
    if np.isfinite(snr):
        out["snr_db"] = snr

    return {k: float(v) for k, v in out.items() if np.isfinite(v)}


# Public list of all metric keys this module can emit. build_priors and
# signal_analysis use this to declare cohort-aggregation order and to
# label the empirical-band lines surfaced to the Diagnostician.
ECG_METRIC_KEYS: tuple[str, ...] = (
    "hr_bpm",
    "rr_cv_pct",
    "sdnn_ms",
    "rmssd_ms",
    "qrs_duration_ms",
    "qt_interval_ms",
    "qtc_bazett_ms",
    "pr_interval_ms",
    "r_amplitude_mv",
    "t_amplitude_mv",
    "baseline_wander_mv_pp",
    "powerline_50hz_mv_rms",
    "powerline_60hz_mv_rms",
    "snr_db",
)


# Human-friendly labels for the empirical-band table surfaced by
# CompareReferenceTool when emitting the ECG branch.
# Metric set restricted to entries that are robust at Pulse's 50 Hz
# native output rate. Dropped metrics either need sub-10 ms timing
# precision (QRS/QT/PR width, T-wave delineation), accurate R-peak
# amplitude capture (R amp can be missed by 50% at 50 Hz), or are
# aliased into garbage (mains hum at 50/60 Hz with fs=50). The cohort
# priors still contain quantile bands for the dropped metrics; the
# runtime comparator iterates over this list, so trimming here removes
# them from the displayed flags without requiring a priors rebuild.
ECG_METRIC_LABELS: tuple[tuple[str, str], ...] = (
    ("hr_bpm",                "HR (bpm)"),
    ("sdnn_ms",               "SDNN (ms)"),
    ("rmssd_ms",              "RMSSD (ms)"),
    ("rr_cv_pct",             "RR CV (%)"),
    ("baseline_wander_mv_pp", "Baseline wander pp (mV)"),
    ("snr_db",                "SNR (dB)"),
)
