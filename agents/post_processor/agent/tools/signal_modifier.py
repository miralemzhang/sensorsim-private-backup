"""Signal modification tools — noise, drift, artifact, and dynamics models.

All models are grounded in peer-reviewed literature and international standards.
References are cited inline.
"""

from __future__ import annotations

import json
import logging
from datetime import datetime, timezone
from typing import Any

import numpy as np

from agents.post_processor.agent.tools.base import Tool

logger = logging.getLogger(__name__)


def _log_modification(store: dict, tool_name: str, params: dict, summary: str, seed: int | None = None) -> None:
    """Record a modification in the provenance log."""
    entry = {
        "tool": tool_name,
        "parameters": {k: v for k, v in params.items() if k != "self"},
        "summary": summary,
        "timestamp": datetime.now(timezone.utc).isoformat(),
    }
    if seed is not None:
        entry["random_seed"] = seed
    store.setdefault("modification_log", []).append(entry)


def _get_time_hours(store: dict, n: int) -> np.ndarray:
    """Return time axis in hours for *n* samples.

    Prefers the actual time array from the loaded data.
    Falls back to constructing from sampling rate (starting at hour 0).
    """
    time_arr = store.get("time") if store else None
    if time_arr is not None and isinstance(time_arr, np.ndarray) and len(time_arr) >= n:
        return time_arr[:n] / 3600.0  # seconds → hours
    # Fallback: construct from fs
    fs = _get_fs(store) if store else 1.0
    return np.arange(n) / (fs * 3600) if fs > 0 else np.arange(n) / 12.0


def _get_fs(store: dict) -> float:
    """Resolve sampling rate from metadata or time array."""
    meta = store.get("metadata", {})
    fs = meta.get("sampling_rate", 0)
    if fs:
        return float(fs)
    time = store.get("time")
    if time is not None and isinstance(time, np.ndarray) and len(time) > 1:
        dt = np.median(np.diff(time))
        return 1.0 / dt if dt > 0 else 1.0
    return 1.0


# ═══════════════════════════════════════════════════════
# 1. ADD SENSOR NOISE
# ══════════���════════════════════════════════════��═══════

class AddSensorNoiseTool(Tool):
    """Inject realistic sensor noise using validated models."""

    name = "add_sensor_noise"
    description = "Add realistic sensor noise to a signal using validated noise models"

    def __init__(self, data_store: dict[str, Any]) -> None:
        self._store = data_store

    @property
    def parameters(self) -> dict[str, Any]:
        return {
            "type": "object",
            "properties": {
                "signal_name": {"type": "string", "description": "Signal to modify"},
                "noise_type": {
                    "type": "string",
                    "enum": ["gaussian", "pink", "quantization", "powerline_50hz", "powerline_60hz",
                             "ar_cgm", "ar_emg", "composite"],
                    "description": "Type of noise to add",
                },
                "snr_db": {"type": "number", "description": "Target SNR in dB (default depends on type)"},
                "parameters": {"type": "object", "description": "Model-specific parameters"},
            },
            "required": ["signal_name", "noise_type"],
        }

    async def execute(self, signal_name: str, noise_type: str, snr_db: float | None = None,
                      parameters: dict | None = None, **_: Any) -> str:
        signals = self._store.get("signals", {})
        if signal_name not in signals:
            return f"Error: Signal '{signal_name}' not found."

        arr = signals[signal_name]
        if not isinstance(arr, np.ndarray):
            return f"Error: Signal '{signal_name}' is not a numeric array."
        if arr.ndim != 1:
            return (f"Error: Signal '{signal_name}' has shape {arr.shape}. "
                    f"Expected 1D array. Please load individual channels.")

        params = parameters or {}
        seed = params.get("seed", None)
        rng = np.random.default_rng(seed)
        fs = _get_fs(self._store)

        # Backup original signal on first modification
        originals = self._store.setdefault("original_signals", {})
        if signal_name not in originals:
            originals[signal_name] = arr.copy()

        original_rms = np.sqrt(np.mean(arr ** 2))

        dispatch = {
            "gaussian": self._gaussian,
            "pink": self._pink,
            "quantization": self._quantization,
            "powerline_50hz": lambda a, s, r, f, p: self._powerline(a, s, r, f, p, freq=50),
            "powerline_60hz": lambda a, s, r, f, p: self._powerline(a, s, r, f, p, freq=60),
            "ar_cgm": self._ar_cgm,
            "ar_emg": self._ar_emg,
            "composite": self._composite,
        }

        func = dispatch.get(noise_type)
        if not func:
            return f"Error: Unknown noise type '{noise_type}'"

        modified = func(arr, snr_db, rng, fs, params)
        self._store["signals"][signal_name] = modified

        new_rms = np.sqrt(np.mean(modified ** 2))
        noise_rms = np.sqrt(np.mean((modified - arr) ** 2))
        actual_snr = 10 * np.log10(original_rms ** 2 / noise_rms ** 2) if noise_rms > 1e-15 else float("inf")

        summary = f"Added {noise_type} noise to '{signal_name}', actual SNR={actual_snr:.1f} dB"
        _log_modification(self._store, "add_sensor_noise", {
            "signal_name": signal_name, "noise_type": noise_type, "snr_db": snr_db,
        }, summary, seed)

        return (
            f"Applied {noise_type} noise to '{signal_name}':\n"
            f"  Original RMS: {original_rms:.6f}\n"
            f"  Noise RMS: {noise_rms:.6f}\n"
            f"  Actual SNR: {actual_snr:.1f} dB\n"
            f"  New signal RMS: {new_rms:.6f}"
        )

    @staticmethod
    def _gaussian(arr: np.ndarray, snr_db: float | None, rng: np.random.Generator,
                  fs: float, params: dict) -> np.ndarray:
        snr = snr_db if snr_db is not None else 24.0
        sig_power = np.mean(arr ** 2)
        noise_power = sig_power / (10 ** (snr / 10))
        noise = rng.normal(0, np.sqrt(noise_power), arr.shape)
        return arr + noise

    @staticmethod
    def _pink(arr: np.ndarray, snr_db: float | None, rng: np.random.Generator,
              fs: float, params: dict) -> np.ndarray:
        """1/f colored noise via Timmer-Koenig (1995)."""
        snr = snr_db if snr_db is not None else 20.0
        beta = params.get("beta", 1.0)  # 1=pink, 2=brown/red
        n = len(arr)

        # Generate colored noise in frequency domain
        freqs = np.fft.rfftfreq(n, d=1.0 / fs)
        freqs[0] = 1.0  # avoid div by zero
        amplitudes = 1.0 / (freqs ** (beta / 2))
        phases = rng.uniform(0, 2 * np.pi, len(freqs))
        spectrum = amplitudes * np.exp(1j * phases)
        noise = np.fft.irfft(spectrum, n=n)

        # Scale to target SNR
        sig_power = np.mean(arr ** 2)
        noise_power_target = sig_power / (10 ** (snr / 10))
        noise = noise * np.sqrt(noise_power_target / np.mean(noise ** 2))
        return arr + noise

    @staticmethod
    def _quantization(arr: np.ndarray, snr_db: float | None, rng: np.random.Generator,
                      fs: float, params: dict) -> np.ndarray:
        """ADC quantization noise."""
        step = params.get("step", 1.0)  # e.g., 1 mg/dL for CGM
        return np.round(arr / step) * step

    @staticmethod
    def _powerline(arr: np.ndarray, snr_db: float | None, rng: np.random.Generator,
                   fs: float, params: dict, freq: float = 50.0) -> np.ndarray:
        """Mains interference at 50/60 Hz with harmonics."""
        amplitude = params.get("amplitude", 0.1)  # mV p-p
        t = np.arange(len(arr)) / fs

        # Fundamental + 3rd harmonic at 20%
        noise = amplitude * np.sin(2 * np.pi * freq * t + rng.uniform(0, 2 * np.pi))
        noise += 0.2 * amplitude * np.sin(2 * np.pi * 3 * freq * t + rng.uniform(0, 2 * np.pi))

        if snr_db is not None:
            sig_power = np.mean(arr ** 2)
            noise_power_target = sig_power / (10 ** (snr_db / 10))
            noise = noise * np.sqrt(noise_power_target / np.mean(noise ** 2))

        return arr + noise

    @staticmethod
    def _ar_cgm(arr: np.ndarray, snr_db: float | None, rng: np.random.Generator,
                fs: float, params: dict) -> np.ndarray:
        """AR(2) CGM sensor noise (Vettoretti et al. 2019, Sensors 19(23):5320).

        v(t) = alpha1 * v(t-T) + alpha2 * v(t-2T) + w(t), T = 5 min
        Defaults from 79 Dexcom G6 traces (median values).
        """
        alpha1 = params.get("alpha1", 1.30)
        alpha2 = params.get("alpha2", -0.42)
        sigma_w = params.get("sigma_w", 3.19)  # mg/dL

        n = len(arr)
        noise = np.zeros(n)
        w = rng.normal(0, sigma_w, n)

        for i in range(2, n):
            noise[i] = alpha1 * noise[i - 1] + alpha2 * noise[i - 2] + w[i]

        return arr + noise

    @staticmethod
    def _ar_emg(arr: np.ndarray, snr_db: float | None, rng: np.random.Generator,
                fs: float, params: dict) -> np.ndarray:
        """Signal-dependent EMG noise (Shin et al. 2017, PLOS ONE)."""
        baseline_uv = params.get("baseline_uv", 3.0)
        scale_factor = params.get("scale_factor", 0.1)

        noise_std = baseline_uv + scale_factor * np.abs(arr)
        noise = rng.normal(0, 1, arr.shape) * noise_std
        return arr + noise

    def _composite(self, arr: np.ndarray, snr_db: float | None, rng: np.random.Generator,
                   fs: float, params: dict) -> np.ndarray:
        """Multi-source noise combination."""
        preset = params.get("preset", "ecg")

        if preset == "ecg":
            # Gaussian baseline (15 uV RMS) + powerline (50 Hz, 0.1 mV) + pink
            result = self._gaussian(arr, 30, rng, fs, {})
            result = self._powerline(result, None, rng, fs, {"amplitude": 0.1}, freq=50)
            result = self._pink(result, 35, rng, fs, {"beta": 1.0})
        elif preset == "cgm":
            # AR(2) sensor noise + quantization (1 mg/dL)
            result = self._ar_cgm(arr, None, rng, fs, params)
            result = self._quantization(result, None, rng, fs, {"step": 1.0})
        elif preset == "emg":
            # Gaussian baseline (3 uV) + powerline + signal-dependent
            result = self._gaussian(arr, 35, rng, fs, {})
            result = self._powerline(result, None, rng, fs, {"amplitude": 0.05}, freq=50)
            result = self._ar_emg(result, None, rng, fs, {"baseline_uv": 3.0})
        else:
            result = self._gaussian(arr, snr_db or 24, rng, fs, {})

        return result


# ═════════════════════════════��═════════════════════════
# 2. ADD SIGNAL DRIFT
# ══════════════════��══════════════════════════════���═════

class AddSignalDriftTool(Tool):
    """Inject baseline drift and calibration artifacts."""

    name = "add_signal_drift"
    description = "Add baseline drift, calibration error, or sensor degradation effects"

    def __init__(self, data_store: dict[str, Any]) -> None:
        self._store = data_store

    @property
    def parameters(self) -> dict[str, Any]:
        return {
            "type": "object",
            "properties": {
                "signal_name": {"type": "string"},
                "drift_type": {
                    "type": "string",
                    "enum": ["baseline_wander", "calibration_drift_cgm", "sensitivity_drift",
                             "sensor_lag", "warmup_transient"],
                },
                "parameters": {"type": "object", "description": "Drift-specific parameters"},
            },
            "required": ["signal_name", "drift_type"],
        }

    async def execute(self, signal_name: str, drift_type: str, parameters: dict | None = None, **_: Any) -> str:
        signals = self._store.get("signals", {})
        if signal_name not in signals:
            return f"Error: Signal '{signal_name}' not found."

        arr = signals[signal_name]
        if not isinstance(arr, np.ndarray):
            return f"Error: Not a numeric array."
        if arr.ndim != 1:
            return (f"Error: Signal '{signal_name}' has shape {arr.shape}. "
                    f"Expected 1D array. Please load individual channels.")

        params = parameters or {}
        fs = _get_fs(self._store)
        seed = params.get("seed", None)
        rng = np.random.default_rng(seed)

        # Backup original signal on first modification
        originals = self._store.setdefault("original_signals", {})
        if signal_name not in originals:
            originals[signal_name] = arr.copy()

        dispatch = {
            "baseline_wander": self._baseline_wander,
            "calibration_drift_cgm": self._calibration_drift_cgm,
            "sensitivity_drift": self._sensitivity_drift,
            "sensor_lag": self._sensor_lag,
            "warmup_transient": self._warmup_transient,
        }

        func = dispatch.get(drift_type)
        if not func:
            return f"Error: Unknown drift type '{drift_type}'"

        original_mean = arr.mean()
        modified = func(arr, fs, rng, params, self._store)
        self._store["signals"][signal_name] = modified

        summary = f"Added {drift_type} to '{signal_name}'"
        _log_modification(self._store, "add_signal_drift", {
            "signal_name": signal_name, "drift_type": drift_type,
        }, summary, seed)

        return (
            f"Applied {drift_type} to '{signal_name}':\n"
            f"  Original mean: {original_mean:.6f}\n"
            f"  New mean: {modified.mean():.6f}\n"
            f"  Max drift: {np.max(np.abs(modified - arr)):.6f}"
        )

    @staticmethod
    def _baseline_wander(arr: np.ndarray, fs: float, rng: np.random.Generator, params: dict, store: dict | None = None) -> np.ndarray:
        """Respiratory-frequency baseline wander for ECG/EMG.

        Chatterjee et al. 2020, IET Signal Processing.
        """
        amplitude = params.get("amplitude", 0.1)  # mV
        resp_freq = params.get("resp_freq", 0.2)  # Hz
        t = np.arange(len(arr)) / fs

        # Sinusoidal at respiratory frequency
        wander = amplitude * np.sin(2 * np.pi * resp_freq * t + rng.uniform(0, 2 * np.pi))

        # Add low-frequency random walk component
        walk_std = params.get("walk_std", amplitude * 0.3)
        walk = np.cumsum(rng.normal(0, walk_std / np.sqrt(fs), len(arr)))
        # Low-pass filter the walk below 0.5 Hz
        if fs > 2:
            from scipy.signal import butter, filtfilt
            b, a = butter(2, 0.5 / (fs / 2), btype="low")
            walk = filtfilt(b, a, walk)
            # Normalize walk amplitude
            walk = walk / (walk.std() + 1e-10) * amplitude * 0.5

        return arr + wander + walk

    @staticmethod
    def _calibration_drift_cgm(arr: np.ndarray, fs: float, rng: np.random.Generator, params: dict, store: dict | None = None) -> np.ndarray:
        """CGM calibration drift (Vettoretti et al. 2019, Sensors).

        IGs(t) = (a0 + a1*t + a2*t^2) * IG_filtered(t) + b0
        """
        # Defaults from Vettoretti 2019 median values
        a0 = params.get("a0", rng.normal(0.95, 0.08))  # gain
        a1 = params.get("a1", rng.normal(0.004, 0.033))  # linear drift day^-1
        a2 = params.get("a2", rng.normal(0.0, 0.003))  # quadratic drift day^-2
        b0 = params.get("b0", rng.normal(6.35, 4.07))  # offset mg/dL

        n = len(arr)
        # Convert sample index to days (assuming 5-min CGM sampling)
        sample_interval_days = 1.0 / (fs * 86400) if fs > 0 else 5.0 / 1440
        t_days = np.arange(n) * sample_interval_days

        gain = a0 + a1 * t_days + a2 * t_days ** 2
        return gain * arr + b0

    @staticmethod
    def _sensitivity_drift(arr: np.ndarray, fs: float, rng: np.random.Generator, params: dict, store: dict | None = None) -> np.ndarray:
        """Multiplicative gain change over sensor lifetime."""
        initial_gain = params.get("initial_gain", 1.0)
        final_gain = params.get("final_gain", 0.95)
        gain = np.linspace(initial_gain, final_gain, len(arr))
        return arr * gain

    @staticmethod
    def _sensor_lag(arr: np.ndarray, fs: float, rng: np.random.Generator, params: dict, store: dict | None = None) -> np.ndarray:
        """First-order transport/processing delay.

        dIG/dt = -(1/tau) * IG(t) + (1/tau) * BG(t)
        CGM Dexcom G6: tau = 3.78 min (Vettoretti et al. 2019)
        """
        tau_min = params.get("tau_min", 3.78)
        tau_s = tau_min * 60
        dt = 1.0 / fs if fs > 0 else 1.0

        alpha = dt / (tau_s + dt)
        lagged = np.zeros_like(arr)
        lagged[0] = arr[0]
        for i in range(1, len(arr)):
            lagged[i] = (1 - alpha) * lagged[i - 1] + alpha * arr[i]
        return lagged

    @staticmethod
    def _warmup_transient(arr: np.ndarray, fs: float, rng: np.random.Generator, params: dict, store: dict | None = None) -> np.ndarray:
        """Initial sensor instability period.

        CGM Dexcom G7: Day 1 MARD 11.9% vs Day 4 MARD 7.2%.
        """
        warmup_hours = params.get("warmup_hours", 2.0)
        noise_multiplier = params.get("noise_multiplier", 2.0)
        decay_hours = params.get("decay_hours", 12.0)

        n = len(arr)
        hours = np.arange(n) / (fs * 3600) if fs > 0 else np.arange(n) / 12.0  # assume 5-min if fs=0

        # Exponential decay of extra noise
        extra_noise_scale = np.ones(n)
        mask = hours < warmup_hours + decay_hours
        extra_noise_scale[mask] = 1 + (noise_multiplier - 1) * np.exp(-hours[mask] / (warmup_hours / 2))

        noise = rng.normal(0, arr.std() * 0.05, n) * extra_noise_scale
        return arr + noise


# ═══════════════════════════════════════════════════════
# 3. ADD MOTION ARTIFACT
# ═══════════════════════════════════════════════════════

class AddMotionArtifactTool(Tool):
    """Inject motion and mechanical artifacts."""

    name = "add_motion_artifact"
    description = "Add motion artifacts, electrode movement, or mechanical interference"

    def __init__(self, data_store: dict[str, Any]) -> None:
        self._store = data_store

    @property
    def parameters(self) -> dict[str, Any]:
        return {
            "type": "object",
            "properties": {
                "signal_name": {"type": "string"},
                "artifact_type": {
                    "type": "string",
                    "enum": ["electrode_shift", "movement_burst", "respiration_modulation",
                             "muscle_artifact", "contact_impedance", "compression_low_cgm"],
                },
                "severity": {"type": "number", "description": "Artifact severity 0.0-1.0 (default: 0.3)"},
                "frequency": {"type": "number", "description": "Events per minute (for event-based artifacts)"},
            },
            "required": ["signal_name", "artifact_type"],
        }

    async def execute(self, signal_name: str, artifact_type: str, severity: float = 0.3,
                      frequency: float | None = None, **_: Any) -> str:
        signals = self._store.get("signals", {})
        if signal_name not in signals:
            return f"Error: Signal '{signal_name}' not found."

        arr = signals[signal_name]
        if not isinstance(arr, np.ndarray):
            return f"Error: Not a numeric array."
        if arr.ndim != 1:
            return (f"Error: Signal '{signal_name}' has shape {arr.shape}. "
                    f"Expected 1D array. Please load individual channels.")

        fs = _get_fs(self._store)
        rng = np.random.default_rng()
        severity = max(0.0, min(1.0, severity))

        # Backup original signal on first modification
        originals = self._store.setdefault("original_signals", {})
        if signal_name not in originals:
            originals[signal_name] = arr.copy()

        dispatch = {
            "electrode_shift": self._electrode_shift,
            "movement_burst": self._movement_burst,
            "respiration_modulation": self._respiration_modulation,
            "muscle_artifact": self._muscle_artifact,
            "contact_impedance": self._contact_impedance,
            "compression_low_cgm": self._compression_low_cgm,
        }

        func = dispatch.get(artifact_type)
        if not func:
            return f"Error: Unknown artifact type '{artifact_type}'"

        modified = func(arr, fs, rng, severity, frequency, self._store)
        self._store["signals"][signal_name] = modified

        summary = f"Added {artifact_type} (severity={severity:.1f}) to '{signal_name}'"
        _log_modification(self._store, "add_motion_artifact", {
            "signal_name": signal_name, "artifact_type": artifact_type, "severity": severity,
        }, summary)

        return (
            f"Applied {artifact_type} to '{signal_name}' (severity={severity:.1f}):\n"
            f"  Max artifact amplitude: {np.max(np.abs(modified - arr)):.6f}\n"
            f"  Artifact RMS: {np.sqrt(np.mean((modified - arr) ** 2)):.6f}"
        )

    @staticmethod
    def _electrode_shift(arr: np.ndarray, fs: float, rng: np.random.Generator,
                         severity: float, freq: float | None, store: dict | None = None) -> np.ndarray:
        """Electrode shift artifact (1-10 Hz, 100-500 ms bursts)."""
        events_per_min = freq or (0.5 + severity * 1.5)
        n = len(arr)
        duration_s = n / fs
        n_events = max(1, int(events_per_min * duration_s / 60))

        result = arr.copy()
        pp_amp = (arr.max() - arr.min())

        for _ in range(n_events):
            onset = rng.integers(0, max(1, n - int(fs * 0.5)))
            duration = int(rng.uniform(0.1, 0.5) * fs)
            end = min(onset + duration, n)
            t = np.arange(end - onset) / fs
            burst_freq = rng.uniform(1, 10)
            amp = pp_amp * severity * rng.uniform(0.5, 5.0)
            decay = np.exp(-t / (duration / fs * 0.3))
            burst = amp * np.sin(2 * np.pi * burst_freq * t) * decay
            result[onset:end] += burst

        return result

    @staticmethod
    def _movement_burst(arr: np.ndarray, fs: float, rng: np.random.Generator,
                        severity: float, freq: float | None, store: dict | None = None) -> np.ndarray:
        """Broadband movement burst (0.5-50 Hz, 0.5-2s)."""
        events_per_min = freq or (0.3 + severity * 1.0)
        n = len(arr)
        duration_s = n / fs
        n_events = max(1, int(events_per_min * duration_s / 60))

        result = arr.copy()

        for _ in range(n_events):
            burst_dur = rng.uniform(0.5, 2.0)
            onset = rng.integers(0, max(1, n - int(burst_dur * fs)))
            samples = int(burst_dur * fs)
            end = min(onset + samples, n)

            noise = rng.normal(0, arr.std() * severity * 2, end - onset)
            # Bandpass 0.5-50 Hz
            if fs > 100:
                from scipy.signal import butter, filtfilt
                b, a = butter(2, [0.5 / (fs / 2), min(50, fs / 2 - 1) / (fs / 2)], btype="band")
                noise = filtfilt(b, a, noise)
            # Envelope
            env = np.hanning(end - onset)
            result[onset:end] += noise * env

        return result

    @staticmethod
    def _respiration_modulation(arr: np.ndarray, fs: float, rng: np.random.Generator,
                                severity: float, freq: float | None, store: dict | None = None) -> np.ndarray:
        """R-wave amplitude modulation at respiratory frequency (Brody effect).

        Amplitude variation: 5-15% of R amplitude.
        """
        resp_rate = rng.uniform(12, 18)  # breaths/min
        resp_freq = resp_rate / 60  # Hz
        mod_depth = 0.05 + severity * 0.10  # 5-15%

        t = np.arange(len(arr)) / fs
        modulation = 1 + mod_depth * np.sin(2 * np.pi * resp_freq * t + rng.uniform(0, 2 * np.pi))
        return arr * modulation

    @staticmethod
    def _muscle_artifact(arr: np.ndarray, fs: float, rng: np.random.Generator,
                         severity: float, freq: float | None, store: dict | None = None) -> np.ndarray:
        """EMG contamination in ECG (5-500 Hz broadband)."""
        amp = arr.std() * severity * 0.3  # 10-50% of QRS
        noise = rng.normal(0, amp, len(arr))

        if fs > 40:
            from scipy.signal import butter, filtfilt
            low = 20 / (fs / 2)
            high = min(300, fs / 2 - 1) / (fs / 2)
            if low < high:
                b, a = butter(2, [low, high], btype="band")
                noise = filtfilt(b, a, noise)
                noise = noise / (noise.std() + 1e-10) * amp

        return arr + noise

    @staticmethod
    def _contact_impedance(arr: np.ndarray, fs: float, rng: np.random.Generator,
                           severity: float, freq: float | None, store: dict | None = None) -> np.ndarray:
        """Time-varying electrode-skin impedance effect."""
        n = len(arr)
        # Slow impedance variation
        impedance_var = np.ones(n)
        n_events = max(1, int(severity * 5))
        for _ in range(n_events):
            center = rng.integers(0, n)
            width = int(rng.uniform(1, 10) * fs)
            attenuation = 1 - severity * rng.uniform(0.1, 0.5)
            start = max(0, center - width // 2)
            end = min(n, center + width // 2)
            impedance_var[start:end] *= attenuation

        # Also increase noise floor in affected regions
        noise_boost = (1 - impedance_var) * arr.std() * 0.5
        noise = rng.normal(0, 1, n) * noise_boost

        return arr * impedance_var + noise

    @staticmethod
    def _compression_low_cgm(arr: np.ndarray, fs: float, rng: np.random.Generator,
                              severity: float, freq: float | None, store: dict | None = None) -> np.ndarray:
        """Pressure-induced false lows in CGM (Helton et al. 2013, PMC3879750).

        V-shaped drop, 25-60 mg/dL below true, 30-90 min duration.
        Events restricted to nighttime window (23:00-05:00).
        """
        n = len(arr)
        # Sampling at 5-min intervals typically
        samples_per_hour = fs * 3600 if fs > 0.01 else 12

        # ~25% probability per night, concentrated 23:00-05:00
        n_events = max(0, rng.poisson(severity * 2))
        result = arr.copy()

        # Use actual time to restrict events to nighttime
        hours = _get_time_hours(store, n) if store else (np.arange(n) / (fs * 3600) if fs > 0.01 else np.arange(n) / 12.0)
        hours_of_day = hours % 24
        night_mask = (hours_of_day >= 23) | (hours_of_day <= 5)
        night_indices = np.where(night_mask)[0]

        for _ in range(n_events):
            if len(night_indices) == 0:
                break  # No nighttime in this data
            # Restrict onset to nighttime window
            onset = rng.choice(night_indices)
            depth = rng.uniform(25, 60)
            duration_samples = int(rng.uniform(0.5, 1.5) * samples_per_hour)
            tau_drop = rng.uniform(5, 10) * (samples_per_hour / 60)  # samples
            tau_recover = rng.uniform(10, 15) * (samples_per_hour / 60)

            for i in range(min(duration_samples, n - onset)):
                midpoint = duration_samples // 2
                if i < midpoint:
                    drop = depth * (1 - np.exp(-i / max(1, tau_drop)))
                else:
                    drop = depth * np.exp(-(i - midpoint) / max(1, tau_recover))
                result[onset + i] -= drop

        return result


# ═══════════════════════════════════════════════════════
# 4. MODIFY SIGNAL DYNAMICS
# ════════════════���══════════════════════════════════════

class ModifySignalDynamicsTool(Tool):
    """Adjust physiological response dynamics for realism."""

    name = "modify_signal_dynamics"
    description = "Adjust physiological dynamics: response timing, variability, coupling"

    def __init__(self, data_store: dict[str, Any]) -> None:
        self._store = data_store

    @property
    def parameters(self) -> dict[str, Any]:
        return {
            "type": "object",
            "properties": {
                "signal_name": {"type": "string"},
                "modification": {
                    "type": "string",
                    "enum": ["add_hrv", "add_brv", "add_bpv", "add_baroreflex_coupling",
                             "adjust_response_time", "add_circadian", "add_ultradian",
                             "add_rsa", "add_fatigue_emg", "add_signal_dropout"],
                },
                "parameters": {"type": "object", "description": "Modification-specific parameters"},
            },
            "required": ["signal_name", "modification"],
        }

    async def execute(self, signal_name: str, modification: str, parameters: dict | None = None, **_: Any) -> str:
        signals = self._store.get("signals", {})
        if signal_name not in signals:
            return f"Error: Signal '{signal_name}' not found."

        arr = signals[signal_name]
        if not isinstance(arr, np.ndarray):
            return f"Error: Not a numeric array."
        if arr.ndim != 1:
            return (f"Error: Signal '{signal_name}' has shape {arr.shape}. "
                    f"Expected 1D array. Please load individual channels.")

        params = parameters or {}
        fs = _get_fs(self._store)
        seed = params.get("seed", None)
        rng = np.random.default_rng(seed)

        # Backup original signal on first modification
        originals = self._store.setdefault("original_signals", {})
        if signal_name not in originals:
            originals[signal_name] = arr.copy()

        dispatch = {
            "add_hrv": self._add_hrv,
            "add_brv": self._add_brv,
            "add_bpv": self._add_bpv,
            "add_baroreflex_coupling": self._add_baroreflex,
            "adjust_response_time": self._adjust_response_time,
            "add_circadian": self._add_circadian,
            "add_ultradian": self._add_ultradian,
            "add_rsa": self._add_rsa,
            "add_fatigue_emg": self._add_fatigue_emg,
            "add_signal_dropout": self._add_signal_dropout,
        }

        func = dispatch.get(modification)
        if not func:
            return f"Error: Unknown modification '{modification}'"

        original_std = arr.std()
        modified = func(arr, fs, rng, params, self._store)
        self._store["signals"][signal_name] = modified

        summary = f"Applied {modification} to '{signal_name}'"
        _log_modification(self._store, "modify_signal_dynamics", {
            "signal_name": signal_name, "modification": modification,
        }, summary, seed)

        return (
            f"Applied {modification} to '{signal_name}':\n"
            f"  Original std: {original_std:.6f}\n"
            f"  New std: {modified.std():.6f}\n"
            f"  Mean change: {modified.mean() - arr.mean():.6f}"
        )

    @staticmethod
    def _add_hrv(arr: np.ndarray, fs: float, rng: np.random.Generator, params: dict, store: dict | None = None) -> np.ndarray:
        """Add HRV per Task Force of ESC/NASPE 1996.

        Modulate RR intervals using inverse-FFT power spectrum synthesis.
        Target SDNN ~50 ms, RMSSD ~42 ms for healthy adult.
        """
        target_sdnn_ms = params.get("sdnn_ms", 50)
        lf_hf_ratio = params.get("lf_hf_ratio", 2.8)
        age_years = params.get("age", 30)

        # Age scaling (Umetani et al. 1998)
        age_factor = max(0.3, 1 - (age_years - 25) * 0.012)
        target_sdnn_ms *= age_factor

        n = len(arr)
        mean_hr = arr.mean()
        mean_rr_s = 60.0 / mean_hr if mean_hr > 0 else 1.0
        target_sdnn_s = target_sdnn_ms / 1000

        # Generate HRV-like variability via spectral synthesis
        freqs = np.fft.rfftfreq(n, d=1.0 / fs)
        psd = np.zeros_like(freqs)

        # VLF: 0.0033-0.04 Hz
        vlf_mask = (freqs >= 0.0033) & (freqs < 0.04)
        psd[vlf_mask] = 1.0

        # LF: 0.04-0.15 Hz
        lf_mask = (freqs >= 0.04) & (freqs < 0.15)
        psd[lf_mask] = lf_hf_ratio

        # HF: 0.15-0.4 Hz
        hf_mask = (freqs >= 0.15) & (freqs < 0.4)
        psd[hf_mask] = 1.0

        # Synthesize
        amplitudes = np.sqrt(psd)
        phases = rng.uniform(0, 2 * np.pi, len(freqs))
        spectrum = amplitudes * np.exp(1j * phases)
        variability = np.fft.irfft(spectrum, n=n)

        # Scale to target SDNN
        if variability.std() > 1e-10:
            variability = variability / variability.std() * target_sdnn_s

        # Convert RR variability to HR variability
        # HR = 60 / RR => dHR ≈ -60/RR^2 * dRR
        hr_variability = -mean_hr ** 2 / 60 * variability

        return arr + hr_variability

    @staticmethod
    def _add_brv(arr: np.ndarray, fs: float, rng: np.random.Generator, params: dict, store: dict | None = None) -> np.ndarray:
        """Breath-to-breath respiration variability.

        Tidal volume CV 19-34% (Loveridge et al. 1984).
        """
        target_cv = params.get("cv_pct", 26.0) / 100
        sigh_freq_per_hour = params.get("sigh_freq", 12)

        n = len(arr)
        mean_val = arr.mean()

        # Add breath-to-breath variability
        variability = rng.normal(0, mean_val * target_cv, n)

        # Low-pass to make physiologically smooth
        if fs > 2:
            from scipy.signal import butter, filtfilt
            cutoff = min(0.5, fs / 4)
            b, a = butter(2, cutoff / (fs / 2), btype="low")
            variability = filtfilt(b, a, variability)
            variability = variability / (variability.std() + 1e-10) * mean_val * target_cv

        result = arr + variability

        # Add sighs (~12/hour, amplitude 2-5x normal)
        duration_s = n / fs
        n_sighs = max(0, rng.poisson(sigh_freq_per_hour * duration_s / 3600))
        for _ in range(n_sighs):
            sigh_center = rng.integers(0, n)
            sigh_width = int(rng.uniform(2, 5) * fs)
            sigh_amp = mean_val * rng.uniform(1, 4)
            start = max(0, sigh_center - sigh_width // 2)
            end = min(n, sigh_center + sigh_width // 2)
            sigh = sigh_amp * np.hanning(end - start)
            result[start:end] += sigh

        return result

    @staticmethod
    def _add_bpv(arr: np.ndarray, fs: float, rng: np.random.Generator, params: dict, store: dict | None = None) -> np.ndarray:
        """Beat-to-beat blood pressure variability.

        SBP SD: 15.2+/-3.5 mmHg (Pstras et al.).
        Mayer waves at ~0.1 Hz.
        """
        target_sd = params.get("sd_mmhg", 15.2)
        mayer_amp = params.get("mayer_amplitude_mmhg", 5.0)

        n = len(arr)
        t = np.arange(n) / fs

        # Mayer waves (~0.1 Hz)
        mayer = mayer_amp * np.sin(2 * np.pi * 0.1 * t + rng.uniform(0, 2 * np.pi))

        # Random variability
        noise = rng.normal(0, target_sd * 0.5, n)
        if fs > 2:
            from scipy.signal import butter, filtfilt
            b, a = butter(2, min(0.5, fs / 4) / (fs / 2), btype="low")
            noise = filtfilt(b, a, noise)

        combined = mayer + noise
        # Scale to target SD
        if combined.std() > 1e-10:
            combined = combined / combined.std() * target_sd

        return arr + combined

    @staticmethod
    def _add_baroreflex(arr: np.ndarray, fs: float, rng: np.random.Generator, params: dict, store: dict | None = None) -> np.ndarray:
        """HR-BP baroreflex coupling.

        BRS: 18.1 ms/mmHg (young), 6.0 ms/mmHg (elderly).
        """
        brs = params.get("brs_ms_per_mmhg", 13.0)
        bp_signal_name = params.get("bp_signal_name")

        # For now, generate synthetic BP variations if not provided
        n = len(arr)
        t = np.arange(n) / fs

        # Mayer waves in BP -> reflected in HR
        bp_var = 5 * np.sin(2 * np.pi * 0.1 * t + rng.uniform(0, 2 * np.pi))

        # HR response: BRS ms/mmHg, with 2-3s sympathetic delay
        delay_samples = int(2.5 * fs)
        hr_response = np.zeros(n)
        for i in range(delay_samples, n):
            # dRR = BRS * dBP => dHR ≈ -HR^2/60 * BRS/1000 * dBP
            mean_hr = arr[i]
            hr_change = -(mean_hr ** 2 / 60) * (brs / 1000) * bp_var[i - delay_samples]
            hr_response[i] = hr_change

        return arr + hr_response

    @staticmethod
    def _adjust_response_time(arr: np.ndarray, fs: float, rng: np.random.Generator, params: dict, store: dict | None = None) -> np.ndarray:
        """Apply physiological response delays."""
        tau_s = params.get("tau_seconds", 10)
        dt = 1.0 / fs if fs > 0 else 1.0
        alpha = dt / (tau_s + dt)

        result = np.zeros_like(arr)
        result[0] = arr[0]
        for i in range(1, len(arr)):
            result[i] = (1 - alpha) * result[i - 1] + alpha * arr[i]
        return result

    @staticmethod
    def _add_circadian(arr: np.ndarray, fs: float, rng: np.random.Generator, params: dict, store: dict | None = None) -> np.ndarray:
        """24-hour circadian rhythm overlay.

        Cosinor model: T(t) = mesor + amplitude * cos(2*pi*(t - acrophase)/24h)
        """
        amplitude = params.get("amplitude", 0.35)  # degC for temp, ~10% for HR
        acrophase_hour = params.get("acrophase_hour", 18.0)
        signal_type = params.get("signal_type", "temperature")

        n = len(arr)
        hours = _get_time_hours(store, n) if store else (np.arange(n) / (fs * 3600) if fs > 0 else np.arange(n) / 12.0)

        # Cosinor model
        circadian = amplitude * np.cos(2 * np.pi * (hours - acrophase_hour) / 24.0)

        if signal_type == "temperature":
            return arr + circadian
        elif signal_type == "heart_rate":
            # ~10% variation
            return arr * (1 + circadian / arr.mean()) if arr.mean() > 0 else arr + circadian
        elif signal_type == "spo2":
            # ~0.8% lower overnight
            return arr + circadian * 0.4
        elif signal_type == "cgm":
            # Dawn phenomenon: 3-6 AM glucose rise
            dawn = np.zeros(n)
            dawn_mask = (hours % 24 >= 3) & (hours % 24 <= 6)
            dawn[dawn_mask] = amplitude * 20  # ~20 mg/dL rise
            return arr + circadian + dawn
        else:
            return arr + circadian

    @staticmethod
    def _add_ultradian(arr: np.ndarray, fs: float, rng: np.random.Generator, params: dict, store: dict | None = None) -> np.ndarray:
        """Sub-circadian rhythms (1-2 hour stochastic oscillations)."""
        amplitude = params.get("amplitude", arr.std() * 0.3)
        period_hours = params.get("period_hours", rng.uniform(1.0, 2.0))

        n = len(arr)
        t = _get_time_hours(store, n) if store else (np.arange(n) / (fs * 3600) if fs > 0 else np.arange(n) / 12.0)

        # Stochastic oscillation (not precisely periodic)
        phase_drift = np.cumsum(rng.normal(0, 0.01, n))
        oscillation = amplitude * np.sin(2 * np.pi * t / period_hours + phase_drift)

        return arr + oscillation

    @staticmethod
    def _add_rsa(arr: np.ndarray, fs: float, rng: np.random.Generator, params: dict, store: dict | None = None) -> np.ndarray:
        """Respiratory Sinus Arrhythmia.

        HR modulation +/-3-8 bpm at respiratory frequency.
        """
        rsa_amplitude = params.get("amplitude_bpm", rng.uniform(3, 8))
        resp_rate = params.get("resp_rate_bpm", 15)
        age = params.get("age", 30)

        # Age decline: < 20% by age > 60
        age_factor = max(0.2, 1 - (age - 20) * 0.02)
        rsa_amplitude *= age_factor

        n = len(arr)
        t = np.arange(n) / fs
        resp_freq = resp_rate / 60

        rsa = rsa_amplitude * np.sin(2 * np.pi * resp_freq * t + rng.uniform(0, 2 * np.pi))
        return arr + rsa

    @staticmethod
    def _add_fatigue_emg(arr: np.ndarray, fs: float, rng: np.random.Generator, params: dict, store: dict | None = None) -> np.ndarray:
        """EMG fatigue progression.

        MDF decrease 10-30%, RMS increase 50-100%.
        """
        mdf_decrease_pct = params.get("mdf_decrease_pct", 15)
        rms_increase_pct = params.get("rms_increase_pct", 75)

        n = len(arr)
        progress = np.linspace(0, 1, n)

        # RMS increase (motor unit recruitment)
        rms_factor = 1 + (rms_increase_pct / 100) * progress
        result = arr * rms_factor

        # MDF decrease via spectral shift (approximate with LP filtering progression)
        if fs > 100:
            from scipy.signal import butter, filtfilt
            # Gradually increase low-pass effect
            block_size = max(1, n // 10)
            for i in range(0, n, block_size):
                end = min(i + block_size, n)
                frac = i / n
                cutoff_reduction = frac * mdf_decrease_pct / 100
                cutoff = min((fs / 2 - 1), fs / 2 * (1 - cutoff_reduction * 0.5))
                if cutoff > 10:
                    b, a = butter(2, cutoff / (fs / 2), btype="low")
                    segment = result[i:end]
                    if len(segment) > 12:
                        result[i:end] = filtfilt(b, a, segment)

        return result

    @staticmethod
    def _add_signal_dropout(arr: np.ndarray, fs: float, rng: np.random.Generator, params: dict, store: dict | None = None) -> np.ndarray:
        """Realistic missing data patterns.

        CGM: median 11.1% missing (Aberer et al. PMC10935383).
        """
        dropout_pct = params.get("dropout_pct", 11.1)
        max_gap_samples = params.get("max_gap_samples", int(fs * 3600 * 2))  # max 2h gap

        result = arr.copy().astype(float)
        n = len(arr)
        total_dropout = int(n * dropout_pct / 100)
        dropped = 0

        while dropped < total_dropout:
            gap_length = rng.integers(1, max(2, min(max_gap_samples, total_dropout - dropped)))
            start = rng.integers(0, max(1, n - gap_length))
            result[start:start + gap_length] = np.nan
            dropped += gap_length

        return result
