"""Signal analysis tools — inspect_signal and compare_reference."""

from __future__ import annotations

import json
import logging
from typing import TYPE_CHECKING, Any

import numpy as np

from agents.post_processor.agent.signal_type_resolver import classify_signal
from agents.post_processor.agent.slot_schemas import (
    BINARY_SIGNAL_TYPES,
    CONTINUOUS_SIGNAL_TYPES,
)
from agents.post_processor.agent.tools.base import Tool

if TYPE_CHECKING:
    from agents.post_processor.agent.blackboard import Blackboard

logger = logging.getLogger(__name__)


# ──────────────────────────────────────────────────────
# Built-in reference ranges (literature-sourced)
# ────────────��─────────────────────────────────────────

REFERENCE_RANGES: dict[str, dict[str, Any]] = {
    "ecg": {
        "qrs_duration_ms": {"normal": (70, 100), "max": 120, "source": "AHA/ACC/HRS 2007"},
        "qt_interval_ms": {"normal": (350, 450), "source": "Standard cardiology"},
        "r_wave_amplitude_mv": {"normal": (0.5, 2.0), "source": "Standard cardiology (Lead II)"},
        "t_wave_amplitude_mv": {"normal": (0.1, 0.5), "source": "ECGWaves.com"},
        "system_noise_uv_pp": {"max": 30, "source": "IEC 60601-2-25"},
        "system_noise_uv_rms": {"max": 15, "source": "AAMI EC11"},
    },
    "heart_rate": {
        "resting_bpm": {"normal": (60, 100), "source": "Standard"},
        "hrv_sdnn_ms": {"mean": 50, "std": 16, "range": (32, 93), "source": "Nunan et al. 2010 (n=21,438)"},
        "hrv_rmssd_ms": {"mean": 42, "std": 15, "range": (19, 75), "source": "Nunan et al. 2010"},
        "lf_hf_ratio": {"mean": 2.8, "std": 2.6, "range": (1.1, 11.6), "source": "Nunan et al. 2010"},
    },
    "blood_pressure": {
        "sbp_mmhg": {"normal": (90, 140), "source": "Standard"},
        "dbp_mmhg": {"normal": (60, 90), "source": "Standard"},
        "beat_sbp_sd_mmhg": {"mean": 15.2, "std": 3.5, "source": "Pstras et al. PMC5394576"},
        "beat_dbp_sd_mmhg": {"mean": 13.0, "std": 2.6, "source": "Pstras et al."},
        "monitor_mean_diff_mmhg": {"max": 5, "source": "ISO 81060-2:2018"},
        "monitor_sd_mmhg": {"max": 8, "source": "ISO 81060-2:2018"},
    },
    "spo2": {
        "normal_pct": {"normal": (95, 100), "source": "Standard"},
        "arms_pct": {"max": 3.0, "source": "ISO 80601-2-61:2025 FDIS"},
        "odi_events_per_hour": {"max_normal": 5, "source": "PMC8889990"},
    },
    "respiration": {
        "tidal_volume_cv_pct": {"mean": 26.0, "std": 7.5, "range": (19, 34), "source": "Loveridge et al. 1984"},
        "respiratory_rate_cv_pct": {"range": (16, 22), "source": "PMC8339683"},
        "sigh_frequency_per_hour": {"normal": 12, "source": "Ramirez 2014"},
        "sigh_amplitude_multiplier": {"range": (2, 5), "source": "Ramirez 2014"},
    },
    "temperature": {
        "circadian_amplitude_degc": {"range": (0.25, 0.5), "source": "PMC7678948"},
        "nadir_hour": {"normal": 4, "source": "PMC7678948"},
        "peak_hour": {"normal": 18, "source": "PMC7678948"},
        "measurement_accuracy_degc": {"max": 0.3, "source": "ISO 80601-2-56:2017"},
    },
    "cgm": {
        "tir_pct": {"min": 70, "source": "Battelino et al. 2019"},
        "tbr_level1_pct": {"max": 4, "source": "Battelino et al. 2019"},
        "tar_level1_pct": {"max": 25, "source": "Battelino et al. 2019"},
        "cv_pct": {"max": 36, "preferred_max": 33, "source": "International Consensus 2019"},
        "mage_normal_mgdl": {"range": (30, 40), "source": "Yu et al. 2018"},
        "mage_t1d_mgdl": {"range": (80, 150), "source": "Yu et al. 2018"},
    },
    "emg": {
        "amplitude_mvc_uv_rms": {"range": (500, 5000), "source": "SENIAM; Konrad 2005"},
        "amplitude_rest_uv_rms": {"range": (1, 5), "source": "Merletti et al. 2020"},
        "mdf_forearm_ext_hz": {"range": (70, 110), "source": "Merletti et al. 2020"},
        "mdf_forearm_flex_hz": {"range": (60, 90), "source": "General literature"},
        "bandwidth_hz": {"range": (20, 500), "dominant": (20, 150), "source": "SENIAM; ISEK"},
    },
    # Continuous wearable IMU (wimusim / RealDisp body-worn layout)
    "imu_accel": {
        "rest_magnitude_ms2":     {"normal": (9.5, 10.1), "source": "1g gravity +/- wearable noise"},
        "activity_magnitude_ms2": {"range": (0, 30), "source": "HAR / RealDisp literature"},
        "walking_step_freq_hz":   {"range": (1.4, 2.4), "source": "gait analysis"},
        "running_step_freq_hz":   {"range": (2.5, 3.5), "source": "gait analysis"},
    },
    "imu_gyro": {
        "rest_magnitude_rads":     {"max": 0.1, "source": "rest"},
        "activity_magnitude_rads": {"range": (0, 10), "source": "HAR literature"},
    },
}


# Binary ambient-sensor reference ranges (virtualhome-style PIR / contact /
# appliance-power traces already resampled to a uint8 grid).
REFERENCE_RANGES_BINARY: dict[str, dict[str, Any]] = {
    "ambient_motion": {
        "duty_cycle_pct":        {"range": (2, 15),  "source": "CASAS occupied-home typical"},
        "events_per_hour":       {"range": (0, 60),  "source": "PIR baseline"},
        "min_active_duration_s": {"min": 2,          "source": "PIR cooldown default 30s"},
    },
    "ambient_contact": {
        "events_per_hour":        {"range": (0, 50),  "source": "door/cupboard daily use"},
        "mean_active_duration_s": {"range": (2, 600), "source": "door open duration"},
    },
    "ambient_power": {
        "duty_cycle_pct":     {"range": (0, 100),   "source": "device-dependent"},
        "mean_on_duration_s": {"range": (60, 7200), "source": "appliance runtime"},
    },
}


# ──────────────────────────────────────────────────────
# Helpers
# ──────────────────────────────────────────────────────


def _binary_stats(arr: np.ndarray, fs: float) -> dict[str, Any]:
    """Duty cycle / events-per-hour / active-duration for a binary trace.

    ``arr`` is assumed to be 0/1 (cast to bool for masking). Rising edges
    count transitions 0 → 1; ``active_durations`` measures runs of 1's.
    Uses the sampling rate to convert sample counts to seconds / hours.
    """
    flat = np.asarray(arr).astype(np.uint8, copy=False).flatten()
    if flat.size == 0:
        return {
            "duty_cycle_pct": 0.0,
            "events_per_hour": 0.0,
            "mean_active_duration_s": 0.0,
            "n_transitions": 0,
        }
    duty_cycle = float(flat.mean())
    duty_cycle_pct = duty_cycle * 100.0

    # rising-edge count (0 → 1)
    diffs = np.diff(flat.astype(np.int16))
    n_rising = int((diffs == 1).sum())
    n_falling = int((diffs == -1).sum())

    # duration measured in seconds (fs == samples/s)
    duration_s = float(len(flat)) / float(fs) if fs > 0 else float(len(flat))
    duration_h = duration_s / 3600.0 if duration_s > 0 else 0.0
    events_per_hour = float(n_rising) / duration_h if duration_h > 0 else 0.0

    # Run-length encode 1-runs for active durations.
    # Pad with zeros so runs at boundaries close properly.
    padded = np.concatenate(([0], flat, [0])).astype(np.int16)
    diff_padded = np.diff(padded)
    starts = np.where(diff_padded == 1)[0]
    ends = np.where(diff_padded == -1)[0]
    active_samples = ends - starts if len(starts) == len(ends) else np.array([], dtype=np.int64)
    if active_samples.size > 0 and fs > 0:
        mean_active_duration_s = float(active_samples.mean()) / float(fs)
    else:
        mean_active_duration_s = 0.0

    return {
        "duty_cycle_pct": duty_cycle_pct,
        "events_per_hour": events_per_hour,
        "mean_active_duration_s": mean_active_duration_s,
        "n_transitions": n_rising + n_falling,
        "n_active_runs": int(active_samples.size),
    }


def _resolve_signal_type(
    bb: "Blackboard | None",
    signal_name: str,
) -> str:
    """Return the authoritative ``signal_type`` for *signal_name*.

    Priority (rev 3 R2):
      1. ``bb.profile.data.signals_summary[signal_name].signal_type``
         (Fact-Sheet — single source of truth once Profiler committed).
      2. ``classify_signal(signal_name)`` channel-name fallback, used when
         no Profile is committed yet (pre-Profiler or unit-test fixtures).
    """
    if bb is not None and bb.profile.data is not None:
        summary = bb.profile.data.signals_summary.get(signal_name)
        if summary is not None:
            return summary.signal_type
    return classify_signal(signal_name)


class InspectSignalTool(Tool):
    """Compute statistical, spectral, and signal-quality features."""

    name = "inspect_signal"
    description = "Analyze a loaded signal: statistics, frequency content, stationarity, morphology, signal quality"

    def __init__(
        self,
        data_store: dict[str, Any],
        *,
        bb: "Blackboard | None" = None,
    ) -> None:
        self._store = data_store
        self._bb = bb

    @property
    def parameters(self) -> dict[str, Any]:
        return {
            "type": "object",
            "properties": {
                "signal_name": {"type": "string", "description": "Name of the signal channel to analyze"},
                "analysis_type": {
                    "type": "string",
                    "enum": ["statistics", "frequency", "stationarity", "morphology", "quality", "all"],
                    "description": "Type of analysis to perform (default: all). Ignored for binary ambient signals — they use a fixed duty-cycle/transition/active-duration branch.",
                },
            },
            "required": ["signal_name"],
        }

    async def execute(self, signal_name: str, analysis_type: str = "all", **_: Any) -> str:
        signals = self._store.get("signals", {})
        if signal_name not in signals:
            available = ", ".join(sorted(signals.keys()))
            return f"Error: Signal '{signal_name}' not found. Available: {available}"

        arr = signals[signal_name]
        if not isinstance(arr, np.ndarray):
            return f"Error: Signal '{signal_name}' is not a numeric array."
        if arr.size == 0:
            return f"Error: Signal '{signal_name}' is empty."

        if arr.ndim > 1:
            return (f"Error: Signal '{signal_name}' has shape {arr.shape}. "
                    f"Analysis requires 1D array. Please load individual channels.")

        fs = self._get_sampling_rate()

        # Rev 3 R2: resolve signal_type from the Blackboard (Fact-Sheet auth source),
        # NOT from arr.dtype or np.unique heuristics.
        signal_type = _resolve_signal_type(self._bb, signal_name)

        # Binary ambient-sensor branch — fixed duty-cycle / events / durations
        if signal_type in BINARY_SIGNAL_TYPES:
            return self._inspect_binary(signal_name, arr, fs, signal_type)

        # Continuous branch (default — same as legacy behaviour)
        results = [
            f"Analysis of '{signal_name}' "
            f"(n={len(arr)}, fs={fs:.1f} Hz, signal_type={signal_type}):"
        ]
        analyses = {
            "statistics": self._statistics,
            "frequency": self._frequency,
            "stationarity": self._stationarity,
            "morphology": self._morphology,
            "quality": self._quality,
        }

        if analysis_type == "all":
            for name, func in analyses.items():
                results.append(f"\n## {name.title()}")
                results.append(func(arr, fs))
        elif analysis_type in analyses:
            results.append(analyses[analysis_type](arr, fs))
        else:
            return f"Error: Unknown analysis type '{analysis_type}'"

        return "\n".join(results)

    @staticmethod
    def _inspect_binary(
        signal_name: str,
        arr: np.ndarray,
        fs: float,
        signal_type: str,
    ) -> str:
        """Fixed binary-trace analysis: duty cycle, events, active durations."""
        stats = _binary_stats(arr, fs)
        duration_s = float(len(arr)) / float(fs) if fs > 0 else float(len(arr))
        lines = [
            f"Binary signal analysis of '{signal_name}' "
            f"(n={len(arr)}, fs={fs:.1f} Hz, signal_type={signal_type}):",
            f"  Duration: {duration_s:.2f} s",
            f"  Duty cycle: {stats['duty_cycle_pct']:.2f}%",
            f"  Events per hour: {stats['events_per_hour']:.2f}",
            f"  Mean active duration: {stats['mean_active_duration_s']:.2f} s",
            f"  Total transitions (rising+falling): {stats['n_transitions']}",
            f"  Distinct active runs: {stats['n_active_runs']}",
        ]
        return "\n".join(lines)

    def _get_sampling_rate(self) -> float:
        meta = self._store.get("metadata", {})
        fs = meta.get("sampling_rate", 0)
        if fs:
            return float(fs)
        # Try to infer from time array (now stored independently)
        time = self._store.get("time")
        if time is not None and isinstance(time, np.ndarray) and len(time) > 1:
            dt = np.median(np.diff(time))
            return 1.0 / dt if dt > 0 else 1.0
        return 1.0

    @staticmethod
    def _statistics(arr: np.ndarray, fs: float) -> str:
        from scipy import stats as sp_stats
        lines = []
        lines.append(f"  Mean: {arr.mean():.6f}")
        lines.append(f"  Std: {arr.std():.6f}")
        lines.append(f"  Min: {arr.min():.6f}")
        lines.append(f"  Max: {arr.max():.6f}")
        lines.append(f"  Range: {arr.max() - arr.min():.6f}")
        lines.append(f"  Skewness: {sp_stats.skew(arr):.4f}")
        lines.append(f"  Kurtosis: {sp_stats.kurtosis(arr):.4f}")
        pcts = np.percentile(arr, [1, 5, 25, 50, 75, 95, 99])
        lines.append(f"  Percentiles (1,5,25,50,75,95,99): {[f'{p:.4f}' for p in pcts]}")
        lines.append(f"  CV%: {(arr.std() / abs(arr.mean()) * 100):.2f}%" if abs(arr.mean()) > 1e-10 else "  CV%: N/A")
        if fs > 1:
            lines.append(f"  Duration: {len(arr) / fs:.2f} s")
        return "\n".join(lines)

    @staticmethod
    def _frequency(arr: np.ndarray, fs: float) -> str:
        from scipy import signal as sp_signal
        lines = []

        # PSD via Welch
        nperseg = min(len(arr), int(fs * 4)) if fs > 1 else min(len(arr), 256)
        if nperseg < 4:
            return "  Insufficient data for frequency analysis."
        freqs, psd = sp_signal.welch(arr, fs=fs, nperseg=nperseg)

        # Dominant frequencies
        peak_indices = np.argsort(psd)[-5:][::-1]
        lines.append("  Dominant frequencies (Hz):")
        for idx in peak_indices:
            if idx < len(freqs):
                lines.append(f"    {freqs[idx]:.3f} Hz — PSD: {psd[idx]:.4e}")

        # Bandwidth (3dB)
        max_psd = psd.max()
        above_3db = freqs[psd >= max_psd / 2]
        if len(above_3db) > 0:
            lines.append(f"  3dB bandwidth: {above_3db[0]:.2f} - {above_3db[-1]:.2f} Hz")

        # Median frequency (MDF)
        cumulative = np.cumsum(psd)
        total_power = cumulative[-1]
        if total_power > 0:
            mdf_idx = np.searchsorted(cumulative, total_power / 2)
            mdf = freqs[min(mdf_idx, len(freqs) - 1)]
            lines.append(f"  Median frequency (MDF): {mdf:.3f} Hz")

            # Mean power frequency (MPF)
            mpf = np.sum(freqs * psd) / total_power
            lines.append(f"  Mean power frequency (MPF): {mpf:.3f} Hz")

            # Total power
            lines.append(f"  Total power: {total_power:.4e}")

        return "\n".join(lines)

    @staticmethod
    def _stationarity(arr: np.ndarray, fs: float) -> str:
        lines = []

        # Windowed mean/variance
        n_windows = min(10, max(2, len(arr) // 100))
        window_size = len(arr) // n_windows
        means = []
        variances = []
        for i in range(n_windows):
            chunk = arr[i * window_size:(i + 1) * window_size]
            means.append(chunk.mean())
            variances.append(chunk.var())

        lines.append(f"  Windowed analysis ({n_windows} windows of {window_size} samples):")
        lines.append(f"    Mean trend: {[f'{m:.4f}' for m in means]}")
        lines.append(f"    Var trend: {[f'{v:.4f}' for v in variances]}")
        lines.append(f"    Mean drift (max-min): {max(means) - min(means):.6f}")
        lines.append(f"    Var ratio (max/min): {max(variances) / min(variances):.4f}" if min(variances) > 1e-12 else "    Var ratio: N/A")

        # ADF test
        try:
            from statsmodels.tsa.stattools import adfuller
            # Use at most 10000 samples for speed
            test_arr = arr[:10000] if len(arr) > 10000 else arr
            result = adfuller(test_arr, maxlag=min(20, len(test_arr) // 4))
            lines.append(f"  ADF test statistic: {result[0]:.4f}")
            lines.append(f"  ADF p-value: {result[1]:.6f}")
            lines.append(f"  Stationary (p < 0.05): {'Yes' if result[1] < 0.05 else 'No'}")
        except ImportError:
            lines.append("  ADF test: statsmodels not available")
        except Exception as e:
            lines.append(f"  ADF test: {e}")

        return "\n".join(lines)

    @staticmethod
    def _morphology(arr: np.ndarray, fs: float) -> str:
        from scipy import signal as sp_signal
        lines = []

        # Peak detection
        height = arr.mean() + 0.5 * arr.std()
        distance = max(1, int(fs * 0.3)) if fs > 1 else 1
        peaks, properties = sp_signal.find_peaks(arr, height=height, distance=distance)

        lines.append(f"  Peaks detected: {len(peaks)}")
        if len(peaks) > 1:
            intervals = np.diff(peaks) / fs if fs > 1 else np.diff(peaks).astype(float)
            lines.append(f"  Mean peak interval: {intervals.mean():.4f} s")
            lines.append(f"  Peak interval std: {intervals.std():.4f} s")
            lines.append(f"  Peak interval CV%: {intervals.std() / intervals.mean() * 100:.2f}%")
            if fs > 1:
                rate = 60.0 / intervals.mean()
                lines.append(f"  Estimated rate: {rate:.1f} /min")

        # Peak amplitudes
        if len(peaks) > 0:
            peak_amps = arr[peaks]
            lines.append(f"  Peak amplitude mean: {peak_amps.mean():.4f}")
            lines.append(f"  Peak amplitude std: {peak_amps.std():.4f}")

        # Auto-correlation for periodicity
        if len(arr) > 10:
            autocorr = np.correlate(arr - arr.mean(), arr - arr.mean(), mode="full")
            autocorr = autocorr[len(autocorr) // 2:]
            autocorr /= autocorr[0] if autocorr[0] != 0 else 1
            # Find first significant peak after zero lag
            ac_peaks, _ = sp_signal.find_peaks(autocorr, height=0.3, distance=max(1, int(fs * 0.2)))
            if len(ac_peaks) > 0:
                period_samples = ac_peaks[0]
                period_s = period_samples / fs if fs > 1 else period_samples
                lines.append(f"  Autocorrelation period: {period_s:.4f} s ({period_samples} samples)")

        return "\n".join(lines)

    @staticmethod
    def _quality(arr: np.ndarray, fs: float) -> str:
        from scipy import stats as sp_stats
        lines = []

        # SQI metrics (Li et al. 2022)
        kurt = sp_stats.kurtosis(arr)
        skew = sp_stats.skew(arr)
        lines.append(f"  SQI_kur (kurtosis): {kurt:.4f} (threshold > 5 for noise-free)")
        lines.append(f"  SQI_skew (skewness): {skew:.4f} (acceptable: -0.8 to 0.8)")

        # Higher-order statistics SQI
        sqi_hos = abs(skew) * kurt / 5 if kurt != 0 else 0
        lines.append(f"  SQI_hos: {sqi_hos:.4f}")

        # SNR estimate (signal variance / noise variance via high-pass residual)
        if fs > 1 and len(arr) > 20:
            try:
                from scipy.signal import butter, filtfilt
                # Estimate noise as high-frequency component
                cutoff = min(fs / 4, 50)
                b, a = butter(4, cutoff / (fs / 2), btype="high")
                noise = filtfilt(b, a, arr)
                signal_var = arr.var()
                noise_var = noise.var()
                if noise_var > 1e-15:
                    snr_db = 10 * np.log10(signal_var / noise_var)
                    lines.append(f"  SQI_snr: {snr_db:.2f} dB (acceptable > 10 dB)")
                else:
                    lines.append("  SQI_snr: Very high (negligible noise)")
            except Exception:
                lines.append("  SQI_snr: Could not estimate")

        # Power ratio for ECG-like signals (5-15 Hz / 0-45 Hz)
        if fs >= 90:
            try:
                from scipy.signal import welch
                freqs, psd = welch(arr, fs=fs, nperseg=min(len(arr), int(fs * 4)))
                band_5_15 = psd[(freqs >= 5) & (freqs <= 15)].sum()
                band_0_45 = psd[(freqs >= 0) & (freqs <= 45)].sum()
                if band_0_45 > 0:
                    sqi_p = band_5_15 / band_0_45
                    lines.append(f"  SQI_p (QRS power ratio 5-15Hz/0-45Hz): {sqi_p:.4f} (ECG range: 0.5-0.8)")
            except Exception:
                pass

        # Missing data
        nan_count = np.isnan(arr).sum()
        if nan_count > 0:
            lines.append(f"  Missing values (NaN): {nan_count} ({nan_count / len(arr) * 100:.2f}%)")
        else:
            lines.append("  Missing values: None")

        return "\n".join(lines)


class CompareReferenceTool(Tool):
    """Compare simulated signal against real-world reference ranges.

    Rev 3 R2: ``signal_type`` is NOT an LLM-visible parameter. It is resolved
    from ``bb.profile.data.signals_summary[signal_name].signal_type`` — the
    Fact-Sheet authoritative source. Falls back to channel-name lookup via
    ``classify_signal()`` when no Profile is committed (pre-Profiler runs
    or unit-test fixtures).
    """

    name = "compare_reference"
    description = "Compare a simulated signal against real-world reference ranges and distributions"

    def __init__(
        self,
        data_store: dict[str, Any],
        *,
        bb: "Blackboard | None" = None,
    ) -> None:
        self._store = data_store
        self._bb = bb

    @property
    def parameters(self) -> dict[str, Any]:
        return {
            "type": "object",
            "properties": {
                "signal_name": {"type": "string", "description": "Name of the signal to compare"},
                "reference_source": {
                    "type": "string",
                    "description": "Optional: path to real-world reference data file for direct comparison",
                },
            },
            "required": ["signal_name"],
        }

    async def execute(
        self,
        signal_name: str,
        reference_source: str | None = None,
        **_: Any,
    ) -> str:
        signals = self._store.get("signals", {})
        if signal_name not in signals:
            available = ", ".join(sorted(signals.keys()))
            return f"Error: Signal '{signal_name}' not found. Available: {available}"

        arr = signals[signal_name]
        if not isinstance(arr, np.ndarray) or arr.size == 0:
            return f"Error: Signal '{signal_name}' is not a valid numeric array."

        if arr.ndim > 1:
            arr = arr.flatten()

        # Authoritative signal_type — Blackboard first, classify_signal() fallback.
        signal_type = _resolve_signal_type(self._bb, signal_name)

        # Binary ambient signals → fixed binary comparison branch.
        if signal_type in BINARY_SIGNAL_TYPES:
            return self._compare_binary(signal_name, arr, signal_type)

        # Unknown signal_type → graceful sanity-check, no reference table.
        if signal_type not in CONTINUOUS_SIGNAL_TYPES:
            return (
                f"Reference comparison for '{signal_name}' "
                f"(type: {signal_type}): no reference available for "
                f"signal_type='{signal_type}'; sanity-check only.\n"
                f"  n={len(arr)}, mean={float(arr.mean()):.4f}, "
                f"sd={float(arr.std()):.4f}, min={float(arr.min()):.4f}, "
                f"max={float(arr.max()):.4f}"
            )

        # Auto-detect SpO2 in fraction (0-1) format and convert to percentage
        if signal_type == "spo2" and arr.max() <= 1.0:
            arr = arr * 100
            results = [
                f"Reference comparison for '{signal_name}' "
                f"(type: {signal_type}, auto-converted from fraction to %):"
            ]
        else:
            results = [
                f"Reference comparison for '{signal_name}' (type: {signal_type}):"
            ]

        # Compare against built-in reference ranges
        ref = REFERENCE_RANGES.get(signal_type, {})
        if ref:
            results.append(f"\n## Built-in Reference Ranges ({signal_type})")
            results.extend(self._compare_ranges(arr, ref, signal_type))
        else:
            results.append(
                f"\n  Warning: No built-in references for signal type '{signal_type}'"
            )

        # Signal-type specific analysis
        fs = self._get_sampling_rate()
        results.extend(self._domain_analysis(arr, signal_type, fs))

        # Direct comparison with reference file
        if reference_source:
            results.append("\n## Direct Reference Comparison")
            results.extend(self._compare_with_reference(arr, reference_source))

        return "\n".join(results)

    def _compare_binary(self, signal_name: str, arr: np.ndarray, signal_type: str) -> str:
        """Compare a resampled binary ambient-sensor trace against the binary table."""
        fs = self._get_sampling_rate()
        stats = _binary_stats(arr, fs)
        ref = REFERENCE_RANGES_BINARY.get(signal_type, {})
        lines = [
            f"Reference comparison for '{signal_name}' (type: {signal_type}, binary):",
            f"  Duty cycle: {stats['duty_cycle_pct']:.2f}%",
            f"  Events per hour: {stats['events_per_hour']:.2f}",
            f"  Mean active duration: {stats['mean_active_duration_s']:.2f} s",
        ]
        if not ref:
            lines.append(
                f"  Warning: No binary reference ranges for signal_type='{signal_type}'."
            )
            return "\n".join(lines)

        lines.append(f"\n## Built-in Binary Reference Ranges ({signal_type})")
        # Key → value in our computed stats
        key_map = {
            "duty_cycle_pct": stats["duty_cycle_pct"],
            "events_per_hour": stats["events_per_hour"],
            "mean_active_duration_s": stats["mean_active_duration_s"],
            "min_active_duration_s": stats["mean_active_duration_s"],  # proxy
            "mean_on_duration_s": stats["mean_active_duration_s"],     # proxy
        }
        for metric, spec in ref.items():
            observed = key_map.get(metric)
            parts = [f"  {metric}:"]
            if observed is not None:
                parts.append(f"observed={observed:.2f}")
            if "range" in spec and isinstance(spec["range"], tuple):
                lo, hi = spec["range"]
                if observed is not None:
                    in_range = lo <= observed <= hi
                    parts.append(f"expected=({lo}, {hi})")
                    parts.append("OK" if in_range else "OUT OF RANGE")
                else:
                    parts.append(f"expected=({lo}, {hi})")
            if "max" in spec:
                parts.append(f"max_allowed={spec['max']}")
            if "min" in spec:
                parts.append(f"min_allowed={spec['min']}")
            if "source" in spec:
                parts.append(f"[{spec['source']}]")
            lines.append(" | ".join(parts))

        return "\n".join(lines)

    def _get_sampling_rate(self) -> float:
        meta = self._store.get("metadata", {})
        fs = meta.get("sampling_rate", 0)
        if fs:
            return float(fs)
        time = self._store.get("time")
        if time is not None and isinstance(time, np.ndarray) and len(time) > 1:
            dt = np.median(np.diff(time))
            return 1.0 / dt if dt > 0 else 1.0
        return 1.0

    @staticmethod
    def _compare_ranges(arr: np.ndarray, ref: dict[str, Any], signal_type: str) -> list[str]:
        lines = []
        signal_mean = arr.mean()
        signal_std = arr.std()

        for metric_name, spec in ref.items():
            line_parts = [f"  {metric_name}:"]

            if "normal" in spec and isinstance(spec["normal"], tuple):
                lo, hi = spec["normal"]
                in_range = lo <= signal_mean <= hi
                line_parts.append(f"signal mean={signal_mean:.4f}, range=({lo}, {hi})")
                line_parts.append("OK" if in_range else "OUT OF RANGE")

            if "mean" in spec and "std" in spec:
                ref_mean = spec["mean"]
                ref_std = spec["std"]
                z = abs(signal_mean - ref_mean) / ref_std if ref_std > 0 else 0
                line_parts.append(f"signal={signal_mean:.4f}, ref={ref_mean}+/-{ref_std}")
                line_parts.append(f"z-score={z:.2f}")

            if "max" in spec:
                line_parts.append(f"max_allowed={spec['max']}")

            if "range" in spec and isinstance(spec["range"], tuple):
                lo, hi = spec["range"]
                line_parts.append(f"expected_range=({lo}, {hi})")

            if "source" in spec:
                line_parts.append(f"[{spec['source']}]")

            lines.append(" | ".join(line_parts))

        return lines

    def _domain_analysis(self, arr: np.ndarray, signal_type: str, fs: float) -> list[str]:
        """Signal-type specific realism checks."""
        lines = [f"\n## Domain-Specific Analysis ({signal_type})"]

        if signal_type == "cgm":
            lines.extend(self._analyze_cgm(arr))
        elif signal_type == "heart_rate":
            lines.extend(self._analyze_hr(arr, fs))
        elif signal_type == "ecg":
            lines.extend(self._analyze_ecg(arr, fs))
        elif signal_type == "emg":
            lines.extend(self._analyze_emg(arr, fs))
        elif signal_type == "blood_pressure":
            lines.extend(self._analyze_bp(arr))
        elif signal_type == "spo2":
            lines.extend(self._analyze_spo2(arr))
        elif signal_type == "respiration":
            lines.extend(self._analyze_resp(arr, fs))
        elif signal_type == "temperature":
            lines.extend(self._analyze_temp(arr, fs))

        return lines

    @staticmethod
    def _analyze_cgm(arr: np.ndarray) -> list[str]:
        lines = []
        # Time in range analysis
        tir = np.mean((arr >= 70) & (arr <= 180)) * 100
        tbr1 = np.mean(arr < 70) * 100
        tar1 = np.mean(arr > 180) * 100
        cv = (arr.std() / arr.mean() * 100) if arr.mean() > 0 else 0
        gmi = 3.31 + 0.02392 * arr.mean()

        lines.append(f"  TIR (70-180 mg/dL): {tir:.1f}% (target >70%)")
        lines.append(f"  TBR Level 1 (<70): {tbr1:.1f}% (target <4%)")
        lines.append(f"  TAR Level 1 (>180): {tar1:.1f}% (target <25%)")
        lines.append(f"  CV%: {cv:.1f}% (target <=36%, preferred <33%)")
        lines.append(f"  GMI: {gmi:.2f}%")
        lines.append(f"  Mean glucose: {arr.mean():.1f} mg/dL")

        # MAGE estimate
        from scipy.signal import find_peaks
        peaks, _ = find_peaks(arr, distance=12)  # ~1h at 5min sampling
        troughs, _ = find_peaks(-arr, distance=12)
        if len(peaks) > 1 and len(troughs) > 1:
            excursions = []
            all_extrema = sorted(
                [(p, "peak") for p in peaks] + [(t, "trough") for t in troughs],
                key=lambda x: x[0],
            )
            for i in range(1, len(all_extrema)):
                diff = abs(arr[all_extrema[i][0]] - arr[all_extrema[i - 1][0]])
                if diff > arr.std():
                    excursions.append(diff)
            if excursions:
                mage = np.mean(excursions)
                lines.append(f"  MAGE estimate: {mage:.1f} mg/dL (normal ~30-40, T1D 80-150)")

        # Check for quantization (integer values)
        arr_clean = arr[~np.isnan(arr)]
        is_integer = len(arr_clean) > 0 and np.all(arr_clean == arr_clean.astype(int))
        lines.append(f"  Quantized to integers: {'Yes' if is_integer else 'No'} (real CGMs output integers)")

        # Check for missing data
        nan_pct = np.isnan(arr).sum() / len(arr) * 100
        lines.append(f"  Missing data: {nan_pct:.1f}% (real: median ~11%)")

        return lines

    @staticmethod
    def _analyze_hr(arr: np.ndarray, fs: float) -> list[str]:
        lines = []
        lines.append(f"  Mean HR: {arr.mean():.1f} bpm")
        lines.append(f"  HR std: {arr.std():.2f} bpm")

        # Convert to RR intervals if this looks like beat-by-beat HR
        rr = 60.0 / arr[arr > 0] * 1000  # ms
        if len(rr) > 10:
            sdnn = rr.std()
            diffs = np.diff(rr)
            rmssd = np.sqrt(np.mean(diffs ** 2))
            lines.append(f"  SDNN: {sdnn:.1f} ms (ref: 50+/-16 ms)")
            lines.append(f"  RMSSD: {rmssd:.1f} ms (ref: 42+/-15 ms)")

            # Check if variability is too low (common simulation deficiency)
            if sdnn < 10:
                lines.append("  WARNING: SDNN < 10 ms — unrealistically low HRV. Real resting HR has SDNN 32-93 ms.")
            if rmssd < 5:
                lines.append("  WARNING: RMSSD < 5 ms — unrealistically low short-term variability.")

        return lines

    @staticmethod
    def _analyze_ecg(arr: np.ndarray, fs: float) -> list[str]:
        lines = []
        amp_range = arr.max() - arr.min()
        lines.append(f"  Amplitude range: {amp_range:.4f}")
        lines.append(f"  RMS: {np.sqrt(np.mean(arr ** 2)):.4f}")

        # Check noise floor
        if fs > 100:
            from scipy.signal import butter, filtfilt
            try:
                b, a = butter(4, 50 / (fs / 2), btype="high")
                noise = filtfilt(b, a, arr)
                noise_rms = np.sqrt(np.mean(noise ** 2))
                lines.append(f"  High-freq noise RMS (>50Hz): {noise_rms:.6f}")
                lines.append(f"  Note: IEC 60601-2-25 requires system noise <= 15 uV RMS")
            except Exception:
                pass

        return lines

    @staticmethod
    def _analyze_emg(arr: np.ndarray, fs: float) -> list[str]:
        lines = []
        rms = np.sqrt(np.mean(arr ** 2))
        lines.append(f"  RMS amplitude: {rms:.4f}")

        if fs > 100:
            from scipy.signal import welch
            freqs, psd = welch(arr, fs=fs, nperseg=min(len(arr), int(fs * 2)))
            cumulative = np.cumsum(psd)
            total = cumulative[-1]
            if total > 0:
                mdf_idx = np.searchsorted(cumulative, total / 2)
                mdf = freqs[min(mdf_idx, len(freqs) - 1)]
                lines.append(f"  Median frequency (MDF): {mdf:.1f} Hz (forearm ext ref: 70-110 Hz)")

        return lines

    @staticmethod
    def _analyze_bp(arr: np.ndarray) -> list[str]:
        lines = []
        lines.append(f"  Mean: {arr.mean():.1f} mmHg")
        lines.append(f"  Std: {arr.std():.2f} mmHg")
        lines.append(f"  Beat-to-beat variability: {'Present' if arr.std() > 3 else 'LOW — may be unrealistic'}")
        return lines

    @staticmethod
    def _analyze_spo2(arr: np.ndarray) -> list[str]:
        lines = []
        # Auto-detect fraction (0-1) vs percentage (0-100) format
        if arr.max() <= 1.0:
            arr_pct = arr * 100
            lines.append("  Note: SpO2 input in fraction format (0-1), converted to percentage")
        else:
            arr_pct = arr
        lines.append(f"  Mean SpO2: {arr_pct.mean():.2f}%")
        lines.append(f"  Std: {arr_pct.std():.3f}%")
        out_range = np.mean((arr_pct < 70) | (arr_pct > 100)) * 100
        lines.append(f"  Values outside 70-100%: {out_range:.1f}%")
        return lines

    @staticmethod
    def _analyze_resp(arr: np.ndarray, fs: float) -> list[str]:
        lines = []
        cv = arr.std() / arr.mean() * 100 if arr.mean() > 0 else 0
        lines.append(f"  CV%: {cv:.1f}% (ref: tidal volume 19-34%, rate 16-22%)")
        if cv < 5:
            lines.append("  WARNING: CV% < 5 — unrealistically regular. Real breathing has substantial variability.")
        return lines

    @staticmethod
    def _analyze_temp(arr: np.ndarray, fs: float) -> list[str]:
        lines = []
        temp_range = arr.max() - arr.min()
        lines.append(f"  Temperature range: {temp_range:.3f} degC")
        lines.append(f"  Mean: {arr.mean():.2f} degC")
        if temp_range < 0.1:
            lines.append("  WARNING: Range < 0.1 degC — no circadian variation detected (expected 0.25-0.5 degC)")
        return lines

    @staticmethod
    def _compare_with_reference(arr: np.ndarray, ref_path: str) -> list[str]:
        """Compare distributions using Wasserstein distance etc."""
        from pathlib import Path as P
        lines = []

        rpath = P(ref_path)
        if not rpath.exists():
            return [f"  Error: Reference file not found: {ref_path}"]

        try:
            if rpath.suffix == ".npz":
                ref_data = np.load(str(rpath))
                ref_arr = ref_data[list(ref_data.files)[0]].flatten()
            elif rpath.suffix == ".npy":
                ref_arr = np.load(str(rpath)).flatten()
            else:
                return [f"  Error: Unsupported reference format: {rpath.suffix}"]
        except Exception as e:
            return [f"  Error loading reference: {e}"]

        from scipy.stats import wasserstein_distance, ks_2samp

        w_dist = wasserstein_distance(arr, ref_arr)
        ks_stat, ks_p = ks_2samp(arr, ref_arr)

        lines.append(f"  Wasserstein distance: {w_dist:.6f}")
        lines.append(f"  KS test statistic: {ks_stat:.6f}")
        lines.append(f"  KS p-value: {ks_p:.6f}")
        lines.append(f"  Distributions match (p > 0.05): {'Yes' if ks_p > 0.05 else 'No'}")

        # Basic distribution comparison
        lines.append(f"  Simulated: mean={arr.mean():.4f}, std={arr.std():.4f}")
        lines.append(f"  Reference: mean={ref_arr.mean():.4f}, std={ref_arr.std():.4f}")

        return lines
