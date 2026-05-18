"""Signal modification tools — noise, drift, artifact, and dynamics models.

All models are grounded in peer-reviewed literature and international standards.
References are cited inline.
"""

from __future__ import annotations

import json
import logging
from datetime import datetime, timezone
from functools import lru_cache
from pathlib import Path
from typing import Any

import numpy as np
from scipy.signal import lfilter

from agents.post_processor.agent.signal_type_resolver import classify_signal
from agents.post_processor.agent.tools.base import Tool


# Per-modification allow-list: which signal types each dynamics modification is
# physically meaningful for. ``None`` means "any continuous signal."
# Bug history: before this gate, the LLM was free to call e.g. ``add_hrv`` on a
# blood_glucose trace, which interpreted glucose values as bpm and stacked
# unphysical noise (mean_hr² scaling factor → ~14000× the intended amplitude).
# Hard physiological bounds enforced after every modifier tool call. Tool
# stacking (e.g., AR(2) noise on top of a near-floor glucose, calibration
# drift composed twice) can drive values into impossible regions; the clamp
# below makes that physically impossible regardless of LLM choices.
# Tuple is (min, max, max_change_per_minute) — the third value is used by
# physiological_warnings() to flag impossibly fast signals (not auto-fixed).
_PHYSIOLOGICAL_BOUNDS: dict[str, tuple[float, float, float]] = {
    # No upper clamp on CGM: severe hyperglycemic excursions in raw mgipsim
    # output legitimately exceed 400 mg/dL (we have observed >500 mg/dL in
    # the demo runs). A 400-cap was masking real out-of-range signal as
    # apparent clipping artifacts and confusing the diagnostician's
    # ceiling-hit warning. Floor stays at 35 mg/dL — physiologically
    # plausible glucose readings cannot go below that.
    "cgm":            (35.0, float("inf"), 15.0),  # mg/dL; meals can drive ~5-15 mg/dL/min
    "heart_rate":     (30.0, 220.0, 10.0),  # bpm
    "blood_pressure": (40.0, 260.0, 20.0),  # mmHg
    "spo2":           (70.0, 100.0,  5.0),  # %
    "respiration":    ( 4.0,  60.0,  5.0),  # breaths/min
    "temperature":    (32.0,  42.0,  0.5),  # °C
    # Lead III ECG, mV. Clinical strips rarely exceed +/- 5 mV. The
    # rate-of-change cap (mV/min) is a poor fit for ECG: a normal QRS
    # upstroke is ~1 mV in ~10 ms = 6000 mV/min, so any meaningful
    # value would trip every beat. We use a very large cap to keep the
    # voltage clamp active while effectively disabling the ROC check.
    "ecg":            (-5.0,   5.0, 1e6),   # mV
}


def _physiologically_clip(arr: np.ndarray, signal_type: str) -> np.ndarray:
    """Hard-clip an array to the physiological bounds for *signal_type*.

    Preserves NaN. Returns the input unchanged if no bounds are configured
    for this signal_type. Applied at the end of every modifier tool to
    prevent stacked transformations from producing impossible values.
    """
    bounds = _PHYSIOLOGICAL_BOUNDS.get(signal_type)
    if bounds is None:
        return arr
    lo, hi, _ = bounds
    out = arr.astype(float, copy=True)
    finite = np.isfinite(out)
    out[finite] = np.clip(out[finite], lo, hi)
    return out


def physiological_warnings(arr: np.ndarray, signal_type: str, fs: float) -> list[str]:
    """Soft warnings about implausible signal behavior (not auto-fixed)."""
    bounds = _PHYSIOLOGICAL_BOUNDS.get(signal_type)
    if bounds is None or not (fs and fs > 0):
        return []
    lo, hi, max_dx_per_min = bounds
    out: list[str] = []
    finite = arr[np.isfinite(arr)]
    if finite.size == 0:
        return out
    if finite.max() >= hi - 1e-6:
        out.append(f"signal hit ceiling {hi} (clipped) — modification may have over-driven values")
    if finite.min() <= lo + 1e-6:
        out.append(f"signal hit floor {lo} (clipped) — modification may have over-driven values")
    # Rate of change check: convert max_dx_per_min into a per-sample threshold
    samples_per_min = fs * 60.0
    if samples_per_min > 0:
        max_dx_per_sample = max_dx_per_min / samples_per_min
        d1 = np.abs(np.diff(arr))
        d1_finite = d1[np.isfinite(d1)]
        if d1_finite.size > 0:
            roc_violations = int(np.sum(d1_finite > max_dx_per_sample))
            if roc_violations > 0:
                out.append(
                    f"{roc_violations} sample(s) exceed physiological max rate "
                    f"{max_dx_per_min} {signal_type}-units/min — possible artifact"
                )
    return out


# Per-sub-type signal-type gates for the four top-level tools.
# ``None`` = sub-type works on any signal_type (e.g., generic ``gaussian``
# noise is signal-agnostic). A non-None set restricts dispatch to those
# signal types — calling outside the set returns an error rather than
# silently producing a meaningless transform on the wrong channel.
#
# Bug history: prior to gating, the LLM could route ``ar_cgm`` to an EMG
# channel (Vettoretti coefficients α₁=1.30, α₂=−0.42 are physiologically
# meaningless there) or ``powerline_50hz`` to a slow numeric channel like
# CGM (CGM is post-ADC; mains hum is filtered out before the sample reaches
# the API). Each Modifier dispatch is expensive (LLM round-trip + tool
# call); failing fast at the gate avoids wasting one on an impossible
# combination.

_NOISE_ALLOWED_TYPES: dict[str, set[str] | None] = {
    # Generic broadband white noise — works on any continuous channel.
    "gaussian":        None,
    # Pink (1/f²) noise — gated to EMG only. ECG was previously eligible
    # but Pulse's only ECG source is 50 Hz, where the 1/f shape is below
    # Nyquist and the modifier produces unphysical jaggedness rather than
    # realistic flicker. If/when a higher-cadence ECG source is added,
    # re-include "ecg".
    "pink":            {"emg"},
    # ADC quantization — gated to EMG only. Pulse ECG is float64 at 50 Hz
    # and the engine already quantizes at display resolution; re-quantizing
    # buries below the Gaussian noise floor.
    "quantization":    {"emg"},
    # Mains hum at the named source frequency. The implementation injects
    # a literal sin(2π·f·t) tone at the named frequency, but ``_powerline``
    # runtime-gates this at fs >= 250 Hz: real clinical pipelines notch-
    # filter mains BEFORE sampling, so a low-rate recording (Pulse's
    # 50 Hz ECG) shows no mains hum at all. With the gate in place,
    # injection only fires on high-rate channels (EMG @ 2048 Hz) where
    # the tone stays below Nyquist and is genuinely the literal mains
    # frequency — never aliased.
    "powerline_50hz":  {"ecg", "emg"},
    "powerline_60hz":  {"ecg", "emg"},
    # AR(2) Vettoretti / Shanghai-fit — CGM-specific.
    "ar_cgm":          {"cgm"},
    # Signal-dependent EMG noise (Shin 2017) — EMG-specific.
    "ar_emg":          {"emg"},
    # Composite pink+mains+harmonics, calibrated to GRABMyo EMG floor —
    # EMG-specific. The preset routes through 1/f + mains harmonics, none
    # of which survive Pulse's 50 Hz ECG cadence.
    "composite":       {"emg"},
}

_DRIFT_ALLOWED_TYPES: dict[str, set[str] | None] = {
    # baseline_wander: slow sinusoid + Gaussian wander. ECG diagnostic
    # convention (respiratory wander 0.15-0.5 Hz). Reasonable for any
    # continuous signal that has a "baseline" concept.
    "baseline_wander":         None,
    # CGM-specific Vettoretti calibration. Already gated explicitly in
    # AddSignalDriftTool.execute, kept here for consistency.
    "calibration_drift_cgm":   {"cgm"},
    # sensitivity_drift: linear gain ramp over the trace — gated to CGM
    # where multi-day sensor lifetime gain decay is real. On Pulse's
    # 30-90 s window the ramp is invisible; ``gain_offset`` is the simpler
    # static-affine alternative if calibration correction is needed.
    "sensitivity_drift":       {"cgm"},
    # sensor_lag: first-order low-pass with CGM-tuned default tau (3.78 min,
    # Vettoretti interstitial-vs-plasma diffusion). Pulse's engine already
    # models HR/BP/SpO2 response physiology, so applying sensor_lag would
    # double-count. Gated to CGM only.
    "sensor_lag":              {"cgm"},
    # gain_offset: constant a·x + b. Signal-agnostic.
    "gain_offset":             None,
}

_ARTIFACT_ALLOWED_TYPES: dict[str, set[str] | None] = {
    # Surface-electrode artifacts: ECG / EMG only. CGM has no electrodes
    # at the skin surface; HR/BP are downstream numerics.
    "electrode_shift":         {"ecg", "emg"},
    # Motion drives spurious HR spikes (motion miscounted as beats), BP
    # wobble (NIBP cuff / invasive line whip), SpO2 dropouts (the
    # dominant pulse-ox artifact in real wearable / ICU data — finger
    # motion breaks the optical path), and RR transients (chest wall
    # motion during cough). Generalized beyond ECG/EMG accordingly.
    "movement_burst":          {"ecg", "emg", "heart_rate", "blood_pressure",
                                "spo2", "respiration"},
    # muscle_artifact: EMG-burst spectrum (50-150 Hz). On Pulse 50 Hz ECG
    # this aliases out of the relevant band; the morphology is EMG-specific
    # anyway. Gated to EMG only.
    "muscle_artifact":         {"emg"},
    # contact_impedance: high-frequency gain wobble (5-30 Hz). Aliases
    # heavily at Pulse's 50 Hz ECG fs. Gated to EMG only.
    "contact_impedance":       {"emg"},
    # Respiration modulation: 0.15-0.5 Hz amplitude ripple from breath
    # cycle. Real on ECG (R-amplitude modulation by lung volume changes
    # the cardiac axis). NOT meaningful on the respiration channel
    # itself — the RR/TV scalar IS the breath; "modulate it by breath
    # cycle" would be a category error (and overlap with `add_brv`).
    "respiration_modulation":  {"ecg"},
}


_DYNAMICS_ALLOWED_TYPES: dict[str, set[str] | None] = {
    "add_hrv":                       {"heart_rate"},
    "add_brv":                       {"respiration"},
    # Renamed from add_bpv. Standard BPV literature includes both LF
    # (0.04-0.15 Hz, Mayer) and HF (0.15-0.5 Hz, respiratory) bands.
    # We carved the LF Mayer band out to `add_baroreflex_coupling`, so
    # what this tool injects is specifically the HF respiratory-band
    # variability — the name reflects the band restriction.
    "add_bp_hf_variability":         {"blood_pressure"},
    "add_baroreflex_coupling":       {"heart_rate", "blood_pressure"},
    "add_rsa":                       {"heart_rate"},
    "add_fatigue_emg":               {"emg"},
    # 24-h cosinor — only meaningful on multi-hour CGM traces. On Pulse's
    # 30-90 s window the cosine contributes <0.1% amplitude change, so
    # gated to CGM only.
    "add_circadian":                 {"cgm"},
    "add_dawn_phenomenon":           {"cgm"},
    "add_baseline_drift":            {"cgm"},
    # adjust_response_time is a low-pass smoothing filter (tau in seconds).
    # Safe on slow signals (HR, BP, CGM, temperature, SpO2) where the
    # physiological time-constant is meaningful. Applied to ECG it
    # flattens QRS morphology to a slow trend — the validator will
    # FAIL the run.
    "adjust_response_time":          {"heart_rate", "blood_pressure",
                                      "cgm", "temperature", "spo2",
                                      "respiration"},
    # rescale_t_wave: morphology-aware T-wave amplitude correction via
    # neurokit2 R/T delineation. Requires fs >= 250 Hz to reliably locate
    # the T-wave window. Pulse's only ECG source is 50 Hz, where the
    # T-wave is ~7 samples and the delineation is unreliable. Gated to
    # an empty set so it can't be selected; restore "ecg" if/when a
    # higher-cadence ECG source is added.
    "rescale_t_wave":                set(),
}

logger = logging.getLogger(__name__)


def _check_subtype_gate(
    tool_label: str,
    param_label: str,
    subtype: str,
    allowed_map: dict[str, set[str] | None],
    signal_name: str,
    signal_type: str,
) -> str | None:
    """Return an error message if ``subtype`` is not allowed for ``signal_type``;
    return ``None`` when the call should proceed.

    ``tool_label`` and ``param_label`` are used to construct a helpful error
    (e.g., "add_sensor_noise / noise_type='powerline_50hz' is not
    applicable to signal 'blood_glucose' (signal_type='cgm'). Allowed:
    {'ecg', 'emg'}").
    """
    allowed = allowed_map.get(subtype)
    if allowed is None:
        return None  # sub-type works on any signal_type
    if signal_type in allowed:
        return None
    return (
        f"Error: {tool_label} {param_label}={subtype!r} is not applicable "
        f"to signal {signal_name!r} (signal_type={signal_type!r}). "
        f"Allowed signal_types: {sorted(allowed)}."
    )


@lru_cache(maxsize=1)
def _cgm_calibration_priors() -> dict | None:
    """Return ``sensor_priors.calibration_drift`` from cgm_priors.json, or
    None when the file is missing or the block is absent.

    Cached for process lifetime. Used by ``_calibration_drift_cgm`` to draw
    Shanghai Libre H calibration coefficients per trace.
    """
    try:
        priors_path = (
            Path(__file__).resolve().parents[2]
            / "skills" / "cgm_realism" / "cgm_priors.json"
        )
        if not priors_path.is_file():
            return None
        p = json.loads(priors_path.read_text(encoding="utf-8"))
        return (p.get("sensor_priors") or {}).get("calibration_drift")
    except Exception:
        return None


def _sample_quantile(rng: np.random.Generator, q: dict | None) -> float | None:
    """Linear-interp sample from a q5/q25/q50/q75/q95 dict.

    Returns None when the band is missing or malformed. The caller decides
    the fallback. Linear interp preserves the empirical skew when the
    quantile spacing is asymmetric (e.g., Shanghai's a_gain band has a
    long lower tail from small-sample OLS fits).
    """
    if not q:
        return None
    qs = (0.05, 0.25, 0.50, 0.75, 0.95)
    vs = (q.get("q5"), q.get("q25"), q.get("q50"), q.get("q75"), q.get("q95"))
    if any(v is None for v in vs):
        return None
    u = float(rng.uniform(0.0, 1.0))
    return float(np.interp(u, qs, vs))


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


def _ar2(n: int, alpha1: float, alpha2: float, sigma_w: float,
         rng: np.random.Generator) -> np.ndarray:
    """AR(2) recursion v[i] = alpha1*v[i-1] + alpha2*v[i-2] + w[i] via lfilter."""
    w = rng.normal(0.0, sigma_w, n)
    return lfilter([1.0], [1.0, -alpha1, -alpha2], w)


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
                    "enum": ["gaussian", "pink", "quantization",
                             "powerline_50hz", "powerline_60hz",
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
        # Defensive coercion: the JSON schema declares snr_db as number but
        # some LLM responses pass it as a string literal (e.g. "15"). The
        # registry's type cast can miss this in nested tool-call args.
        if isinstance(snr_db, str):
            try:
                snr_db = float(snr_db)
            except ValueError:
                return f"Error: snr_db must be numeric, got string '{snr_db}'"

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

        gate_err = _check_subtype_gate(
            "add_sensor_noise", "noise_type", noise_type,
            _NOISE_ALLOWED_TYPES,
            signal_name, classify_signal(signal_name),
        )
        if gate_err:
            return gate_err

        modified = func(arr, snr_db, rng, fs, params)
        modified = _physiologically_clip(modified, classify_signal(signal_name))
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
        """Mains interference at 50/60 Hz with harmonics.

        Gated at fs >= 250 Hz: real clinical pipelines apply a 50/60 Hz
        notch filter BEFORE sampling, so a low-rate recording (e.g.
        Pulse's 50 Hz ECG) shows no mains hum at all. Injecting an
        aliased tone (60 Hz → 10 Hz at fs=50, sitting in the QRS / T-wave
        band) would teach a downstream encoder a spurious "this is
        synthetic" signature. Below the threshold we return the array
        unchanged and emit a warning.
        """
        if fs < 250.0:
            logger.warning(
                "_powerline skipped: fs=%.1f Hz < 250 Hz threshold. "
                "Real clinical pipelines notch-filter mains before "
                "sampling, so low-rate ECG has no mains hum to model.",
                fs,
            )
            return arr.copy()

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

        v(t) = alpha1 * v(t-T_ref) + alpha2 * v(t-2*T_ref) + w(t)

        Coefficients are fit at T_ref = 5 min (Dexcom G6). Running the same
        recursion at a different sampling interval would give the wrong
        autocorrelation in real time — adjacent samples would be 1 min apart
        instead of 5, producing noise that is far spikier than what real CGM
        sensors emit. Instead, generate the noise on the native 5-min grid
        (where the coefficients are valid) and linearly interpolate to the
        target sampling rate. Linear interp preserves the temporal correlation
        between real samples while filling in the higher-rate grid smoothly.

        Params:
          alpha1, alpha2:     AR(2) coefficients (default Vettoretti medians).
          sigma_w:            driving-noise SD at T_ref (default 3.19 mg/dL).
          sampling_T_ref_min: sampling interval the coefficients were fit at
                              (default 5.0; do not override unless you re-fit).

        snr_db, when provided, rescales the generated noise to hit the
        requested signal-to-noise ratio (default behavior leaves it in the
        absolute mg/dL units Vettoretti specifies).
        """
        alpha1 = params.get("alpha1", 1.30)
        alpha2 = params.get("alpha2", -0.42)
        sigma_w = float(params.get("sigma_w", 3.19))
        T_ref_min = float(params.get("sampling_T_ref_min", 5.0))

        n = len(arr)
        T_actual_min = (1.0 / fs / 60.0) if fs and fs > 0 else T_ref_min

        if abs(T_actual_min - T_ref_min) < 0.05:
            noise = _ar2(n, alpha1, alpha2, sigma_w, rng)
        else:
            # Generate on the native 5-min grid covering the same real-time
            # span, then interpolate to the target.
            duration_min = max(T_ref_min, n * T_actual_min)
            n_ref = max(2, int(np.ceil(duration_min / T_ref_min)) + 1)
            noise_ref = _ar2(n_ref, alpha1, alpha2, sigma_w, rng)
            t_ref = np.arange(n_ref) * T_ref_min
            t_target = np.arange(n) * T_actual_min
            noise = np.interp(t_target, t_ref, noise_ref)

        if snr_db is not None:
            sig_power = float(np.mean(arr ** 2))
            target_noise_power = sig_power / (10 ** (snr_db / 10))
            actual_noise_power = float(np.mean(noise ** 2))
            if actual_noise_power > 1e-15:
                noise *= np.sqrt(target_noise_power / actual_noise_power)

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
                             "sensor_lag", "gain_offset"],
                },
                "parameters": {
                    "type": "object",
                    "description": (
                        "Drift-specific parameters. For 'gain_offset' (any "
                        "continuous signal): {gain: float (default 1.0, "
                        "multiplicative), offset: float (default 0.0, "
                        "additive in signal's native units)} — use this to "
                        "rescale ECG R-amplitude or apply a constant DC "
                        "shift. For "
                        "'calibration_drift_cgm' (CGM only): {a0, a1, a2, "
                        "b0} per Vettoretti 2019."
                    ),
                },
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
            "gain_offset": self._gain_offset,
        }

        func = dispatch.get(drift_type)
        if not func:
            return f"Error: Unknown drift type '{drift_type}'"

        gate_err = _check_subtype_gate(
            "add_signal_drift", "drift_type", drift_type,
            _DRIFT_ALLOWED_TYPES,
            signal_name, classify_signal(signal_name),
        )
        if gate_err:
            return gate_err

        original_mean = arr.mean()
        modified = func(arr, fs, rng, params, self._store)
        modified = _physiologically_clip(modified, classify_signal(signal_name))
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
        """CGM calibration bias — static per-trace ``a0 * IG + b0``.

        Originally a polynomial in t (Vettoretti's a0 + a1·t + a2·t²)
        modeling drift across a 14-day sensor wear period. We dropped the
        polynomial because:
          • Our simulated traces are 1 day, so a1·t and a2·t² contribute
            < 1 mg/dL over the trace — below the AR(2) noise floor.
          • The Shanghai dataset has no day-since-insert metadata, so the
            a1/a2 distributions can't be refit empirically anyway.

        Defaults are device-conditional:
          • When ``cgm_priors.json`` has ``sensor_priors.calibration_drift``
            (Shanghai FreeStyle Libre H, OLS fit on CGM/CBG paired samples
            across 85 patients), sample a0 and b0 from those quantile
            bands. This matches the target device our cohort priors come
            from.
          • Otherwise fall back to Vettoretti 2019 medians (Dexcom G6,
            a0=0.95, b0=+6.35 mg/dL) — published literature reference.

        Shanghai-fit samples are clamped to physiologically plausible
        bounds before use:
          • a0 ∈ [0.85, 1.15] — gain within ±15% of unity
          • b0 ∈ [-15, +20] mg/dL — offset within real-sensor envelope

        The raw Shanghai band has a wide artefactual tail (q5 a_gain ≈ 0.41)
        driven by small-sample OLS fits with a noisy fingerstick reference;
        the clamp filters those without losing the legitimate per-patient
        spread. Explicit user-supplied a0/b0 bypass the clamp so test
        scenarios can exercise edge cases.
        """
        priors = _cgm_calibration_priors()
        if priors:
            a0_sample = _sample_quantile(rng, priors.get("a_gain"))
            b0_sample = _sample_quantile(rng, priors.get("b_offset_mgdl"))
        else:
            a0_sample = None
            b0_sample = None
        # Vettoretti Dexcom G6 medians as the literature fallback.
        if a0_sample is None:
            a0_sample = 0.95
        if b0_sample is None:
            b0_sample = 6.35
        # Clamp Shanghai draws to the physiologically plausible envelope.
        a0_sample = float(np.clip(a0_sample, 0.85, 1.15))
        b0_sample = float(np.clip(b0_sample, -15.0, 20.0))

        a0 = float(params.get("a0", a0_sample))
        b0 = float(params.get("b0", b0_sample))
        return a0 * arr + b0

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
    def _gain_offset(arr: np.ndarray, fs: float, rng: np.random.Generator, params: dict, store: dict | None = None) -> np.ndarray:
        """Constant affine transform: ``arr * gain + offset``.

        Signal-agnostic. Primary use: rescaling ECG amplitudes
        (R-amp / T-amp / overall envelope) to match an empirical band,
        or applying a constant DC shift. Distinct from
        ``sensitivity_drift`` (time-varying gain) and
        ``calibration_drift_cgm`` (CGM-specific Vettoretti model).
        """
        gain = float(params.get("gain", 1.0))
        offset = float(params.get("offset", 0.0))
        return arr * gain + offset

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
                             "muscle_artifact", "contact_impedance"],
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
        }

        func = dispatch.get(artifact_type)
        if not func:
            return f"Error: Unknown artifact type '{artifact_type}'"

        gate_err = _check_subtype_gate(
            "add_motion_artifact", "artifact_type", artifact_type,
            _ARTIFACT_ALLOWED_TYPES,
            signal_name, classify_signal(signal_name),
        )
        if gate_err:
            return gate_err

        modified = func(arr, fs, rng, severity, frequency, self._store)
        modified = _physiologically_clip(modified, classify_signal(signal_name))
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
                    "enum": ["add_hrv", "add_brv", "add_bp_hf_variability",
                             "add_baroreflex_coupling",
                             "adjust_response_time", "add_circadian",
                             "add_dawn_phenomenon",
                             "add_baseline_drift",
                             "add_rsa", "add_fatigue_emg",
                             "rescale_t_wave"],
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

        signal_type = classify_signal(signal_name)
        allowed = _DYNAMICS_ALLOWED_TYPES.get(modification, None)
        if allowed is not None and signal_type not in allowed:
            return (
                f"Error: '{modification}' is not applicable to signal "
                f"'{signal_name}' (signal_type='{signal_type}'). "
                f"This modification expects one of: {sorted(allowed)}. "
                f"Pick a modification from this tool that matches the signal "
                f"type, or use a different tool (e.g. add_sensor_noise, "
                f"add_signal_drift, add_motion_artifact)."
            )
        # add_circadian dispatches on params['signal_type'] internally and
        # silently falls through to "temperature" mode if missing — make sure
        # it sees the right type when called on cgm/spo2/etc.
        if modification == "add_circadian" and "signal_type" not in params:
            params = {**params, "signal_type": signal_type}

        # Backup original signal on first modification
        originals = self._store.setdefault("original_signals", {})
        if signal_name not in originals:
            originals[signal_name] = arr.copy()

        dispatch = {
            "add_hrv": self._add_hrv,
            "add_brv": self._add_brv,
            "add_bp_hf_variability": self._add_bp_hf_variability,
            "add_baroreflex_coupling": self._add_baroreflex,
            "adjust_response_time": self._adjust_response_time,
            "add_circadian": self._add_circadian,
            "add_dawn_phenomenon": self._add_dawn_phenomenon,
            "add_baseline_drift": self._add_baseline_drift,
            "add_rsa": self._add_rsa,
            "add_fatigue_emg": self._add_fatigue_emg,
            "rescale_t_wave": self._rescale_t_wave,
        }

        func = dispatch.get(modification)
        if not func:
            return f"Error: Unknown modification '{modification}'"

        original_std = arr.std()
        modified = func(arr, fs, rng, params, self._store)
        modified = _physiologically_clip(modified, classify_signal(signal_name))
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

        NOTE: Strictly, BRV is *rate* variability (driven by respiratory
        timing). Real tidal-volume variability (TVV) is a distinct
        physiological quantity driven by chemoreflex / arousal / sigh
        events, not by breath timing. We currently overload this single
        modifier for both RR and TV channels — adequate for v1 cohort
        comparisons, but the sigh-event injection at the tail is what
        makes it usable on TV. If you start caring about within-breath
        TV structure (CO2-driven depth modulation, anesthesia-induced
        tidal volume drift), split this into ``add_brv`` (RR only) and
        ``add_tvv`` (TV-specific, chemoreflex-driven).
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
    def _add_bp_hf_variability(arr: np.ndarray, fs: float, rng: np.random.Generator, params: dict, store: dict | None = None) -> np.ndarray:
        """Blood pressure HF-band variability (0.15–0.5 Hz).

        Renamed from ``_add_bpv`` to make the band restriction explicit.
        Standard BPV literature covers both LF (0.04–0.15 Hz, Mayer)
        and HF (0.15–0.5 Hz, respiratory) bands. The LF Mayer band is
        owned by ``add_baroreflex_coupling`` (which models it as an
        anti-correlated HR↔BP loop), so this tool injects only HF
        respiratory-coupled and faster beat-to-beat variability.
        Splitting prevents stacking the two modifiers from
        double-injecting Mayer power.

        Reference: SBP SD ~5-10 mmHg in the 0.15-0.5 Hz band for the
        intra-op surgical cohort (VitalDB priors).
        """
        target_sd = float(params.get("sd_mmhg", 6.0))

        n = len(arr)
        if n < 4 or fs <= 0:
            return arr.copy()

        # Generate broadband noise then bandpass to (0.15 Hz, min(0.5, fs/4) Hz).
        # The lower edge excludes the Mayer band (~0.1 Hz); the upper edge is
        # capped at fs/4 to stay well below Nyquist on any cadence.
        noise = rng.normal(0, 1, n)
        if fs > 2 * 0.15:
            from scipy.signal import butter, filtfilt
            lo_norm = 0.15 / (fs / 2)
            hi_norm = min(0.5, fs / 4) / (fs / 2)
            if 0 < lo_norm < hi_norm < 1:
                try:
                    b, a = butter(2, [lo_norm, hi_norm], btype="band")
                    noise = filtfilt(b, a, noise)
                except Exception:
                    pass

        if noise.std() > 1e-10:
            noise = noise / noise.std() * target_sd

        return arr + noise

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
            # Smooth circadian modulation only — no dawn step. Use the
            # dedicated `add_dawn_phenomenon` sub-type for the focal 3-8 AM
            # cortisol/GH rise; combining both here used to produce a
            # rectangular +amplitude·20 mg/dL plateau (unphysical) on top
            # of the cosine.
            return arr + circadian
        else:
            return arr + circadian

    @staticmethod
    def _add_baseline_drift(arr: np.ndarray, fs: float, rng: np.random.Generator,
                            params: dict, store: dict | None = None) -> np.ndarray:
        """Slow wandering of the baseline glucose level when no event is firing.

        Real CGM traces show the baseline itself drifting 15-30 mg/dL over
        2-4 hours from insulin sensitivity changes, sympathetic tone,
        gradual carbohydrate absorption, etc. The simulator output sits
        on a clean physiological curve; AR(2) sensor noise on top doesn't
        capture this slower, larger-amplitude wander. This tool generates
        an Ornstein-Uhlenbeck process and adds it to the signal.

        Params:
          amplitude_mgdl:    stationary SD of the drift (default 20 mg/dL)
          time_scale_hours:  characteristic mean-reversion time τ (default 3.0)
          floor_mgdl:        clamp final values at this minimum (default 35)
          ceiling_mgdl:      clamp final values at this maximum (default ∞ — no upper clamp)
        """
        amplitude = float(params.get("amplitude_mgdl", 20.0))
        tau_h = float(params.get("time_scale_hours", 3.0))
        floor_mgdl = float(params.get("floor_mgdl", 35.0))
        ceiling_mgdl = float(params.get("ceiling_mgdl", float("inf")))

        n = len(arr)
        if n == 0 or not (fs and fs > 0):
            return arr.copy()

        # Discrete OU: x[t+1] = (1 - dt/τ) x[t] + σ √dt z
        # Stationary variance = σ² τ / 2  ⇒  σ = amplitude · √(2/τ)
        tau_samples = max(1.0, tau_h * 3600.0 * fs)
        theta = 1.0 / tau_samples
        sigma = amplitude * np.sqrt(2.0 * theta)
        z = rng.normal(0.0, 1.0, n)
        drift = np.zeros(n)
        decay = 1.0 - theta
        for i in range(1, n):
            drift[i] = decay * drift[i - 1] + sigma * z[i]

        result = arr.astype(float, copy=True)
        finite = np.isfinite(result)
        result[finite] = result[finite] + drift[finite]
        result[finite] = np.clip(result[finite], floor_mgdl, ceiling_mgdl)
        return result

    @staticmethod
    def _add_dawn_phenomenon(arr: np.ndarray, fs: float, rng: np.random.Generator,
                             params: dict, store: dict | None = None) -> np.ndarray:
        """Inject the dawn phenomenon — a 20-50 mg/dL pre-waking glucose rise.

        Driven by overnight cortisol/growth-hormone surges; characteristic
        of T1DM but variable day-to-day. This is a SEPARATE event from
        :meth:`_add_circadian` (which models the broad ~24h pattern); the
        dawn rise is a focal 03:00-08:00 bump with sampled magnitude.

        Params:
          magnitude_range_mgdl:  [low, high] rise amount (default [20, 50])
          start_hour:            rise begins (default 3.0)
          peak_hour:             apex hour-of-day (default 7.0)
          end_hour:              decay back to baseline (default 9.0)
          prevalence_per_day:    probability dawn fires on each day (default 0.7)
          ceiling_mgdl:          clamp at this maximum (default ∞ — no upper clamp)
        """
        mag_lo, mag_hi = params.get("magnitude_range_mgdl", [20.0, 50.0])
        start_h = float(params.get("start_hour", 3.0))
        peak_h = float(params.get("peak_hour", 7.0))
        end_h = float(params.get("end_hour", 9.0))
        prevalence = float(params.get("prevalence_per_day", 0.7))
        ceiling_mgdl = float(params.get("ceiling_mgdl", float("inf")))

        n = len(arr)
        if n == 0 or not (fs and fs > 0):
            return arr.copy()
        result = arr.astype(float, copy=True)
        hours = _get_time_hours(store, n) if store else (
            np.arange(n) / (fs * 3600.0)
        )

        # Iterate over each day in the trace; flip a coin per day.
        days = np.unique((hours // 24).astype(int))
        for d in days:
            if rng.uniform(0, 1) > prevalence:
                continue
            magnitude = float(rng.uniform(mag_lo, mag_hi))
            day_offset = float(d) * 24.0
            window_mask = (
                (hours >= day_offset + start_h)
                & (hours <= day_offset + end_h)
            )
            idx = np.where(window_mask)[0]
            if idx.size == 0:
                continue
            window_hours = hours[idx]
            # Triangle: 0 at start, magnitude at peak, decay to 0 at end.
            kernel = np.zeros_like(window_hours)
            rise_mask = window_hours < day_offset + peak_h
            decay_mask = ~rise_mask
            rise_span = max(1e-6, peak_h - start_h)
            decay_span = max(1e-6, end_h - peak_h)
            kernel[rise_mask] = (window_hours[rise_mask] - (day_offset + start_h)) / rise_span
            kernel[decay_mask] = 1.0 - (window_hours[decay_mask] - (day_offset + peak_h)) / decay_span
            kernel = np.clip(kernel, 0.0, 1.0)

            for k_idx, i in enumerate(idx):
                if not np.isfinite(result[i]):
                    continue
                result[i] += magnitude * kernel[k_idx]

        finite = np.isfinite(result)
        result[finite] = np.minimum(result[finite], ceiling_mgdl)
        return result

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
    def _rescale_t_wave(arr: np.ndarray, fs: float, rng: np.random.Generator, params: dict, store: dict | None = None) -> np.ndarray:
        """Morphology-aware T-wave rescaling — adjusts T:R ratio without
        touching QRS.

        Uses ``neurokit2.ecg_delineate`` (DWT method) to find T-wave
        windows per beat. Inside each window, scales the deviation from
        a per-beat isoelectric baseline (estimated from the PR segment
        / pre-Q region) by the requested factor. Falls back to a
        windowed gain on a fixed-offset T-window relative to each
        R-peak when delineation fails.

        Parameters:
          ``t_gain`` (float, default 1.0): multiplicative scale on the
            T-wave deviation from baseline. Use < 1 to flatten T,
            > 1 to amplify, negative to invert.
          ``preserve_baseline`` (bool, default True): when True, only
            the deviation is scaled and the local baseline is
            preserved. When False, the absolute T-wave samples are
            scaled (less physiological).
        """
        t_gain = float(params.get("t_gain", 1.0))
        preserve_baseline = bool(params.get("preserve_baseline", True))
        if arr.size < int(fs * 2) or fs <= 0:
            return arr  # too short for any meaningful T-wave detection

        # Try neurokit2 delineation first (best precision when fs >= 100 Hz)
        try:
            import neurokit2 as nk
            cleaned = np.asarray(nk.ecg_clean(arr, sampling_rate=fs), dtype=float)
            rpeaks = np.asarray(
                nk.ecg_findpeaks(cleaned, sampling_rate=fs)["ECG_R_Peaks"],
                dtype=int,
            )
            t_onsets = t_offsets = None
            if rpeaks.size >= 2 and fs >= 100.0:
                import warnings as _warn
                with _warn.catch_warnings():
                    _warn.simplefilter("ignore")
                    _, info = nk.ecg_delineate(
                        cleaned, rpeaks=rpeaks, sampling_rate=fs,
                        method="dwt", show=False,
                    )
                if isinstance(info, dict):
                    t_onsets = np.asarray(info.get("ECG_T_Onsets") or [], dtype=float)
                    t_offsets = np.asarray(info.get("ECG_T_Offsets") or [], dtype=float)
        except Exception:
            rpeaks = np.array([], dtype=int)
            t_onsets = t_offsets = None

        result = arr.copy().astype(float)
        n = arr.size
        if rpeaks.size < 2:
            return result  # cannot localize T-windows; no-op

        # Median RR for default fallback windows (T usually starts ~80 ms
        # post-R-peak and ends ~half-RR after R)
        rr_samples = float(np.median(np.diff(rpeaks)))

        for i, ri in enumerate(rpeaks):
            # Determine T-window start/end for this beat
            if t_onsets is not None and t_offsets is not None and \
               i < t_onsets.size and i < t_offsets.size and \
               np.isfinite(t_onsets[i]) and np.isfinite(t_offsets[i]):
                t_lo = int(t_onsets[i])
                t_hi = int(t_offsets[i])
            else:
                t_lo = int(ri + 0.08 * fs)
                t_hi = int(ri + min(rr_samples * 0.55, 0.45 * fs))
            t_lo = max(0, min(n - 1, t_lo))
            t_hi = max(t_lo + 1, min(n, t_hi))

            # Per-beat baseline: median of the PR / pre-Q region
            base_lo = max(0, int(ri - 0.20 * fs))
            base_hi = max(base_lo + 1, int(ri - 0.05 * fs))
            if base_hi > base_lo:
                baseline = float(np.median(result[base_lo:base_hi]))
            else:
                baseline = 0.0

            window = result[t_lo:t_hi]
            if preserve_baseline:
                rescaled = baseline + (window - baseline) * t_gain
            else:
                rescaled = window * t_gain
            result[t_lo:t_hi] = rescaled

        return result
