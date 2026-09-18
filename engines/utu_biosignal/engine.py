"""UTUBiosignalEngine -- BaseEngine wrapper for the vendored UTU synthetic ECG/PPG framework.

Upstream: https://github.com/UTU-Health-Research/framework_for_synthetic_biosignals
(commit 020298e2c76b126d60901a26bbda2030cc5315a2, MIT). Paper: Karhinoja et al.,
arXiv:2408.16291v1. See PROVENANCE.md for the patch list and known deviations.

Contract implemented here (all decisions recorded in PROVENANCE.md):

* One ``simulate()`` call produces BOTH an ECG and a PPG channel on one shared
  beat-interval (RR) sequence: the ECG generator draws the RR sequence, and the
  PPG generator is fed exactly that sequence. Upstream crops each channel with
  its own random 0-0.25 s start, so the two channels have a random relative
  phase ("shared RR intervals, independently cropped, random phase offset");
  the realized R-peak -> PPG-peak offsets are reported in ``metadata``.
* Output is exactly ``duration_s * sampling_rate_hz`` samples per channel. UTU
  has no duration parameter (``number_of_beats`` doubles as a beat count and a
  seconds budget), so the wrapper generates with a margin and crops.
* No renormalization: the clean waveform is min-max normalized to [0, 1] by
  upstream and noise is added on top (so noisy output may leave [0, 1]).
* UTU has no seed API and uses the numpy / stdlib global RNGs; generation runs
  under a module lock with both RNGs seeded from ``random_seed`` and their
  global state restored afterwards, so concurrent in-process runs stay
  deterministic and do not perturb other engines.
"""

from __future__ import annotations

import contextlib
import io
import json
import math
import random
import threading
from pathlib import Path
from typing import Any

import numpy as np

from engines.base import BaseEngine, SimulationResult
from engines.registry import EngineRegistry

from .utu.beat_interval_generator import BeatIntervalGenerator
from .utu.ecg_generator import ECGGenerator, ECGWavePrms
from .utu.noise_generator import NoiseGenerator, NoiseType
from .utu.ppg_generator import PPGGenerator, PPGWavePrms

ENGINE_DIR = Path(__file__).resolve().parent

# UTU draws every random quantity from the numpy and stdlib *global* RNGs and
# NoiseGenerator keeps class-level shared dicts, so generation is serialized.
_GEN_LOCK = threading.Lock()

UPSTREAM = {
    "repo": "https://github.com/UTU-Health-Research/framework_for_synthetic_biosignals",
    "commit": "020298e2c76b126d60901a26bbda2030cc5315a2",
    "license": "MIT (c) 2026 Katri Karhinoja",
    "paper": "Karhinoja et al., arXiv:2408.16291v1",
}

# Label values written by upstream (ecg_generator.py create_label calls and
# ppg_generator.py peak/foot labelling); label blocks are 5 samples wide.
LABEL_ENCODING = {
    "ecg_wave_label": {"0": "none", "1": "P", "2": "T", "3": "R"},
    "ppg_wave_label": {"0": "none", "1": "foot", "2": "systolic_peak"},
    "label_width_samples": 5,
}

BEAT_SHARING = "shared RR intervals, independently cropped, random phase offset"

# Wrapper length recipe (validated in the onboarding plan): noise duration
# D + 5 s and a 25 % beat-count margin; on shortfall the margin grows x1.5.
_NOISE_MARGIN_S = 5.0
_BEAT_MARGIN = 1.25
_MAX_ATTEMPTS = 3

_ECG_WAVES = ("p", "q", "r", "s", "t")
_PPG_WAVES = ("fst", "snd")
_BI_FIELDS = (
    "mu", "a", "std", "b", "yc", "hrv_method1", "bc", "bf",
    "lf", "lf_power", "hf", "hf_power", "vlf", "vlf_power", "hrvc",
    "mu_new", "step_i", "step_f", "step",
)

_SCHEMA_CACHE: dict | None = None


def _schema_defaults() -> dict[str, Any]:
    """Defaults from PARAMETERS.json so ``simulate()`` also works without ``run()``."""
    global _SCHEMA_CACHE
    if _SCHEMA_CACHE is None:
        with open(ENGINE_DIR / "PARAMETERS.json", "r", encoding="utf-8") as f:
            _SCHEMA_CACHE = json.load(f)
    return {k: v["default"] for k, v in _SCHEMA_CACHE["parameters"].items()}


def _noise_type(p: dict[str, Any], sig: str, duration_s: float) -> NoiseType:
    return NoiseType(
        name=str(p[f"{sig}_noise_name"]),
        duration=duration_s,
        amplitude=float(p[f"{sig}_noise_amplitude"]),
        alpha=float(p[f"{sig}_noise_alpha"]),
        c=float(p[f"{sig}_noise_c"]),
        wn=float(p[f"{sig}_noise_wn"]),
        point_bool=bool(p[f"{sig}_noise_point_bool"]),
        point_freq=float(p[f"{sig}_noise_point_freq"]),
        point_value=float(p[f"{sig}_noise_point_value"]),
    )


def _noise_generator(p: dict[str, Any], sig: str, fs: int, duration_s: float) -> NoiseGenerator:
    return NoiseGenerator(
        fs=fs,
        noise_type=_noise_type(p, sig, duration_s),
        artifact_bool=bool(p[f"{sig}_artifact_bool"]),
        artifact_type=str(p[f"{sig}_artifact_type"]),
        artifact_amp=float(p[f"{sig}_artifact_amp"]),
        artifact_start=float(p[f"{sig}_artifact_start"]),
        artifact_length=float(p[f"{sig}_artifact_length"]),
        artifact_idx=float(p[f"{sig}_artifact_idx"]),
    )


def _ecg_prms(p: dict[str, Any], kind: str) -> ECGWavePrms:
    return ECGWavePrms(*[float(p[f"ecg_{kind}_{w}"]) for w in _ECG_WAVES])


def _ppg_prms(p: dict[str, Any], kind: str) -> PPGWavePrms:
    return PPGWavePrms(*[float(p[f"ppg_{kind}_{w}"]) for w in _PPG_WAVES])


def _beat_count(p: dict[str, Any], noise_dur: float, margin: float) -> int:
    """Beat budget so that the generated signal covers ``noise_dur`` seconds.

    ``number_of_beats`` is used by upstream both as a beat count and as a
    seconds budget, so the output lasts about N * min(mu, 1/mu) seconds. With a
    heart-rate step the effective mean RR moves to ``mu_new``; both extremes
    are covered by using the slowest and fastest of the two.
    """
    mu = float(p["bi_mu"])
    if bool(p["bi_step"]):
        mu_lo = min(mu, float(p["bi_mu_new"]))
        mu_hi = max(mu, float(p["bi_mu_new"]))
    else:
        mu_lo = mu_hi = mu
    return int(math.ceil(noise_dur * max(mu_hi, 1.0 / mu_lo) * margin)) + 2


def _split_labels(noise_labels: list, n_out: int) -> tuple[str, np.ndarray, str, np.ndarray]:
    """Turn upstream ``noise_labels`` into (noise_str, noise_amp, artifact_str, artifact_amp).

    Upstream returns ``[]`` for a clean channel; otherwise a list whose first
    entry is the (single-segment) noise label and whose last entry is the
    artifact label. Arrays are cropped to ``n_out`` (upstream's
    ``combine_signal_noise`` leaves the artifact array uncropped).
    """
    if not noise_labels:
        return "none", np.zeros(n_out), "none", np.zeros(n_out)
    noise_str, noise_arr = noise_labels[0]
    art_str, art_arr = noise_labels[-1]
    noise_arr = _fit_length(np.asarray(noise_arr, dtype=float), n_out)
    art_arr = _fit_length(np.asarray(art_arr, dtype=float), n_out)
    return str(noise_str), noise_arr, str(art_str), art_arr


def _fit_length(arr: np.ndarray, n_out: int) -> np.ndarray:
    if len(arr) >= n_out:
        return arr[:n_out]
    pad_value = arr[-1] if len(arr) else 0.0
    return np.concatenate([arr, np.full(n_out - len(arr), pad_value)])


def _run_centers(label: np.ndarray, value: int) -> np.ndarray:
    """Centre index of every contiguous block where ``label == value``."""
    idx = np.flatnonzero(label == value)
    if idx.size == 0:
        return np.array([], dtype=float)
    cuts = np.flatnonzero(np.diff(idx) > 1) + 1
    return np.array([float(g.mean()) for g in np.split(idx, cuts)])


def _offset_stats(ecg_lab: np.ndarray, ppg_lab: np.ndarray, fs: int) -> dict[str, Any]:
    """Nearest-neighbour R-peak -> PPG systolic-peak offsets in seconds."""
    r = _run_centers(ecg_lab, 3)
    k = _run_centers(ppg_lab, 2)
    stats: dict[str, Any] = {
        "observed_ecg_r_count": int(r.size),
        "observed_ppg_peak_count": int(k.size),
        "ppg_minus_r_pair_count": 0,
        "ppg_minus_r_offset_median_s": None,
        "ppg_minus_r_offset_min_s": None,
        "ppg_minus_r_offset_max_s": None,
    }
    if r.size == 0 or k.size == 0:
        return stats
    offs = np.array([(k[np.argmin(np.abs(k - ri))] - ri) / fs for ri in r])
    stats.update({
        "ppg_minus_r_pair_count": int(offs.size),
        "ppg_minus_r_offset_median_s": float(np.median(offs)),
        "ppg_minus_r_offset_min_s": float(offs.min()),
        "ppg_minus_r_offset_max_s": float(offs.max()),
    })
    return stats


@EngineRegistry.register
class UTUBiosignalEngine(BaseEngine):
    """UTU synthetic ECG + PPG on a shared beat-interval sequence."""

    # Pure Python; concurrency is handled by the module lock instead.
    requires_subprocess_isolation: bool = False

    @property
    def name(self) -> str:
        return "utu_biosignal"

    @property
    def version(self) -> str:
        return "1.0.0"

    @property
    def modality(self) -> str:
        return "ecg_ppg"

    @property
    def description(self) -> str:
        return (
            "UTU flexible framework for synthetic ECG and PPG (Karhinoja et al.) -- "
            "shared-beat ECG+PPG waveforms with PSD-based noise and NSTDB artifacts"
        )

    def simulate(self, params: dict[str, Any]) -> SimulationResult:
        p = {**_schema_defaults(), **params}

        D = float(p["duration_s"])
        fs = int(p["sampling_rate_hz"])
        seed = int(p["random_seed"])
        n_out = int(round(D * fs))
        noise_dur = D + _NOISE_MARGIN_S

        captured = io.StringIO()
        with _GEN_LOCK:
            np_state = np.random.get_state()
            py_state = random.getstate()
            try:
                gen = self._generate_under_lock(p, fs, seed, n_out, noise_dur, captured)
            finally:
                np.random.set_state(np_state)
                random.setstate(py_state)

        ecg, ecg_lab, ecg_noise_labels, beats_s = gen["ecg"]
        ppg, ppg_lab, ppg_noise_labels = gen["ppg"]

        ecg = np.asarray(ecg, dtype=float)[:n_out]
        ppg = np.asarray(ppg, dtype=float)[:n_out]
        ecg_lab = np.asarray(ecg_lab, dtype=float)[:n_out]
        ppg_lab = np.asarray(ppg_lab, dtype=float)[:n_out]

        ecg_noise_str, ecg_noise_amp, ecg_art_str, ecg_art_amp = _split_labels(ecg_noise_labels, n_out)
        ppg_noise_str, ppg_noise_amp, ppg_art_str, ppg_art_amp = _split_labels(ppg_noise_labels, n_out)

        signals = {
            "ecg": ecg,
            "ppg": ppg,
            "ecg_wave_label": ecg_lab,
            "ppg_wave_label": ppg_lab,
            "ecg_noise_amplitude_trace": ecg_noise_amp,
            "ppg_noise_amplitude_trace": ppg_noise_amp,
            "ecg_artifact_amplitude_trace": ecg_art_amp,
            "ppg_artifact_amplitude_trace": ppg_art_amp,
        }
        time = np.arange(n_out, dtype=float) / fs

        signal_units = {
            name: ("label" if name.endswith("_wave_label") else "normalized_au")
            for name in signals
        }

        beats_list = [float(x) for x in np.asarray(beats_s, dtype=float).tolist()]
        metadata: dict[str, Any] = {
            "sampling_rate_hz": fs,
            "duration_s": D,
            "n_samples": n_out,
            "random_seed": seed,
            "clean_signal_range": [0.0, 1.0],
            "signal_units": signal_units,
            "label_encoding": LABEL_ENCODING,
            "ecg_noise_label": ecg_noise_str,
            "ecg_artifact_label": ecg_art_str,
            "ppg_noise_label": ppg_noise_str,
            "ppg_artifact_label": ppg_art_str,
            # Full RR sequence generated with margin; only the first ~duration_s
            # seconds of it fall inside the output window.
            "generated_beat_intervals_s": beats_list,
            "n_generated_beats": len(beats_list),
            "number_of_beats_requested": gen["number_of_beats"],
            "noise_duration_s": noise_dur,
            "length_margin": gen["margin"],
            "generation_attempts": gen["attempts"],
            "beat_sharing": BEAT_SHARING,
            "upstream": UPSTREAM,
        }
        metadata.update(_offset_stats(ecg_lab, ppg_lab, fs))
        stdout_text = captured.getvalue().strip()
        if stdout_text:
            metadata["upstream_stdout"] = stdout_text

        simulation_config = {
            "duration_s": D,
            "sampling_rate_hz": fs,
            "random_seed": seed,
            "number_of_beats": gen["number_of_beats"],
            "noise_duration_s": noise_dur,
            "ecg_noise_enabled": bool(p["ecg_noise_enabled"]),
            "ppg_noise_enabled": bool(p["ppg_noise_enabled"]),
        }

        return SimulationResult(
            signals=signals,
            time=time,
            metadata=metadata,
            simulation_config=simulation_config,
            parameters_used=dict(params),
            engine_name=self.name,
            engine_version=self.version,
        )

    # ------------------------------------------------------------------
    def _generate_under_lock(
        self,
        p: dict[str, Any],
        fs: int,
        seed: int,
        n_out: int,
        noise_dur: float,
        captured: io.StringIO,
    ) -> dict[str, Any]:
        margin = _BEAT_MARGIN
        last_lengths = (0, 0)
        for attempt in range(1, _MAX_ATTEMPTS + 1):
            # Re-seed on every attempt so the result is a pure function of
            # (params, seed) regardless of how many attempts were needed.
            np.random.seed(seed)
            random.seed(seed)
            n_beats = _beat_count(p, noise_dur, margin)

            # Fresh objects every time: upstream generate() mutates its own
            # configuration (beat_interval_generator.n, number_of_beats,
            # hrvc/bc/yc zeroing, noise_list durations, artifact_length).
            ng_ecg = _noise_generator(p, "ecg", fs, noise_dur)  # always built: _hrv_gen needs it
            ng_ppg = _noise_generator(p, "ppg", fs, noise_dur)

            big_ecg = BeatIntervalGenerator(
                n=n_beats,
                noise_generator=ng_ecg,
                **{f: p[f"bi_{f}"] for f in _BI_FIELDS},
            )
            ecg_gen = ECGGenerator(
                noise_generator=ng_ecg if bool(p["ecg_noise_enabled"]) else None,
                beat_interval_generator=big_ecg,
                fs=fs,
                number_of_beats=n_beats,
                ecg_amplitude=_ecg_prms(p, "amplitude"),
                ecg_width=_ecg_prms(p, "width"),
                ecg_distance=_ecg_prms(p, "distance"),
                ecg_symmetry=_ecg_prms(p, "symmetry"),
            )
            with contextlib.redirect_stdout(captured):
                ecg, ecg_lab, ecg_noise_labels, beats_s = ecg_gen.generate()

            big_ppg = BeatIntervalGenerator(
                beat_intervals=[float(x) for x in beats_s],
                noise_generator=ng_ppg,
            )
            ppg_gen = PPGGenerator(
                noise_generator=ng_ppg if bool(p["ppg_noise_enabled"]) else None,
                beat_interval_generator=big_ppg,
                fs=fs,
                number_of_beats=len(beats_s),
                ppg_amplitude=_ppg_prms(p, "amplitude"),
                ppg_width=_ppg_prms(p, "width"),
                ppg_distance=_ppg_prms(p, "distance"),
            )
            with contextlib.redirect_stdout(captured):
                ppg, ppg_lab, ppg_noise_labels, _ = ppg_gen.generate()

            last_lengths = (len(ecg), len(ppg))
            if min(last_lengths) >= n_out:
                return {
                    "ecg": (ecg, ecg_lab, ecg_noise_labels, beats_s),
                    "ppg": (ppg, ppg_lab, ppg_noise_labels),
                    "number_of_beats": int(n_beats),
                    "margin": float(margin),
                    "attempts": attempt,
                }
            margin *= 1.5

        raise RuntimeError(
            f"utu_biosignal: generated signal shorter than requested after {_MAX_ATTEMPTS} attempts "
            f"(ecg={last_lengths[0]}, ppg={last_lengths[1]}, needed={n_out}, "
            f"bi_mu={p['bi_mu']}, bi_step={p['bi_step']}, bi_mu_new={p['bi_mu_new']})"
        )
