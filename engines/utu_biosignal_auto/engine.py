"""UTUBiosignalAutoEngine -- BaseEngine wrapper around the automatically
reproduced UTU synthetic ECG/PPG generator, driven with calibrated wave
parameters.

The scientific implementation is the candidate delivered by the
SensorSim-auto-discovery **workflow 4 v2, open_resources arm** (Slurm job
21886080, discovery job
``discovery_98e41793dd65_6850dfdc25cf437d9d09e86864cb2f06``).  It was written
by the reproduction agents from the paper (Karhinoja et al., arXiv:2408.16291)
alone, without access to the released source.  That candidate lives
**untouched** under ``candidate/`` (``engine.py``, ``runner.py``,
``PARAMETERS.json``, ``DEFAULT_REQUEST.json``, ``README.md``,
``validate.py``); every file is byte-identical to the campaign workspace and
its SHA-256 digests are listed in ``PROVENANCE.md``.  Only ``candidate/__init__.py``
was added here so the tree imports as a package.

The candidate's own defaults for the seven wave parameters (P, Q, R, S, T;
Sys, Dias) are the midpoints of the paper's Table II ranges.  This engine does
NOT use them: ``PARAMETERS.json`` next to this file carries, as pinned
defaults, the wave parameters of the **balanced reference-assisted
calibration** of 2026-09-08 (``calibration/best_parameters.json``), and the
wrapper hands them to the candidate through the request's ``waves`` list --
the same override path the candidate's own ``runner.py`` accepts.  The
candidate code is not modified for this.

Nothing in this module changes the science.  It only

* registers the candidate under the SensorSim engine name ``utu_biosignal_auto``,
* maps the flat ``BaseEngine``-validated parameter dict onto the candidate's
  nested request (``beat`` / ``gamma`` / ``hr_step`` / ``noise`` / ``waves``),
* calls the candidate's ``generate(request)`` twice with the **same seed**,
  once with ``modality='ecg'`` and once with ``modality='ppg'`` (user
  decision 2026-09-15: one run yields both channels).  Because the candidate
  draws the beat-interval innovations first and the noise spectrum second
  from one seeded RNG, the two channels share the beat-interval sequence AND
  the normalized noise realization (each channel scales it by its own clean
  std).  This is recorded in the result metadata, and
* converts the two responses into one ``SimulationResult`` (six channels:
  noisy, clean and noise per modality) without adding derived channels.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import numpy as np

from engines.base import BaseEngine, SimulationResult
from engines.registry import EngineRegistry

# Regular sub-package import keeps candidate/engine.py unmodified.
from .candidate import engine as _candidate

ENGINE_DIR = Path(__file__).resolve().parent
CANDIDATE_DIR = ENGINE_DIR / "candidate"
CALIBRATION_DIR = ENGINE_DIR / "calibration"

MODALITIES = ("ecg", "ppg")
WAVE_NAMES = {"ecg": ("P", "Q", "R", "S", "T"), "ppg": ("Sys", "Dias")}
WAVE_KEYS = ("d", "a", "w", "m")

# Provenance of the reproduction and of the calibration; the digests are
# re-checked by test/test_utu_biosignal_auto_engine.py.
REPRODUCTION: dict[str, Any] = {
    "harness": "SensorSim-auto-discovery workflow 4 v2 (claim-ledger paper reproduction)",
    "arm": "open_resources",
    "addendum": "none",
    "target": "utu_biosignals",
    "paper": "arXiv:2408.16291v1 (Karhinoja et al., 2024)",
    "campaign_root": (
        "/u/siruili3ucla/SensorSim-auto-discovery-outputs/utu-biosignals/"
        "workflow4-v2-21886080-open_resources"
    ),
    "discovery_job_id": "discovery_98e41793dd65_6850dfdc25cf437d9d09e86864cb2f06",
    "slurm_job_id": 21886080,
    "repository_commit": "215f015105e61225440dcaebf08dd532d4c646d9",
    "model": "claude-opus-4-8",
    "candidate_digest": "03635983fa76ab4c52da706dceec33fb0445c1588183ad704dd2067961214f11",
    "candidate_engine_sha256": (
        "d81c55b178525a2a734a440edf5bc81ddb4f029a066ff5c024f8d1eed91e3462"
    ),
    "candidate_parameters_sha256": (
        "862f11f8aa49b1439fdf679b2bf1710c7f24b66c13142e1dbcbbc940a10970cc"
    ),
}

CALIBRATION: dict[str, Any] = {
    "identity": "reference-assisted calibration of existing wave parameters, NOT paper-only blind reproduction",
    "revision": "utu-parameter-calibration-balanced-v1",
    "locked_at": "2026-09-08T23:04:57.825988+00:00",
    "results_dir": (
        "/u/siruili3ucla/SensorSim-auto-discovery/vis/v4/w4_v2/resources/"
        "results-utu-w4-v2-calibration-20260908T224623Z-balanced"
    ),
    "best_parameters_sha256": (
        "75d525a12aba54ad7679cb3cbc883e9bc717808f04da84330a7e8f63a7428729"
    ),
    "wave_sign": "physiological",
    "note": (
        "ECG and PPG each use one set of wave parameters shared across all cases; "
        "the calibration searched d, a and width only and did not constrain wave "
        "polarity or order, so wave names no longer guarantee physiological meaning."
    ),
}

SIGNAL_DESCRIPTION = {
    "ecg": "noisy ECG = ecg_clean + ecg_noise (candidate response `signal`, modality ecg)",
    "ecg_clean": "clean ECG waveform, candidate native units (baseline: zero median after linear detrend)",
    "ecg_noise": "model-PSD noise added to the ECG (all-zero when noise_enabled is false)",
    "ppg": "noisy PPG = ppg_clean + ppg_noise (candidate response `signal`, modality ppg)",
    "ppg_clean": "clean PPG waveform, candidate native units (baseline: zero median after linear detrend)",
    "ppg_noise": "model-PSD noise added to the PPG (all-zero when noise_enabled is false)",
}

_SCHEMA_CACHE: dict | None = None


def _schema() -> dict:
    global _SCHEMA_CACHE
    if _SCHEMA_CACHE is None:
        with open(ENGINE_DIR / "PARAMETERS.json", "r", encoding="utf-8") as f:
            _SCHEMA_CACHE = json.load(f)
    return _SCHEMA_CACHE


def _schema_defaults() -> dict[str, Any]:
    """Defaults from PARAMETERS.json so ``simulate()`` also works without ``run()``
    and so ``depends_on``-gated parameters dropped by ``validate_params`` are
    still present."""
    return {k: v["default"] for k, v in _schema()["parameters"].items() if v.get("default") is not None}


def calibrated_waves(params: dict[str, Any], modality: str) -> list[dict[str, Any]]:
    """The candidate ``waves`` list for one modality from the flat parameters
    (missing keys fall back to the PARAMETERS.json defaults)."""
    p = {**_schema_defaults(), **params}
    return [
        {"name": name, **{k: float(p[f"{modality}_wave_{name}_{k}"]) for k in WAVE_KEYS}}
        for name in WAVE_NAMES[modality]
    ]


def build_request(params: dict[str, Any], modality: str) -> dict[str, Any]:
    """Map the flat SensorSim parameter dict onto the candidate's nested request.

    Every key written here is one the candidate's ``DEFAULTS`` already has, so
    ``candidate.engine._merge`` overrides leaves only.  Missing flat parameters
    fall back to the PARAMETERS.json defaults.
    """
    if modality not in MODALITIES:
        raise ValueError(f"modality must be one of {MODALITIES}, got {modality!r}")
    p = {**_schema_defaults(), **params}
    mains_enabled = bool(p["noise_mains_enabled"])
    return {
        "modality": modality,
        "fs": float(p["sampling_rate_hz"]),
        "duration_s": float(p["duration_s"]),
        "seed": int(p["random_seed"]),
        "min_interval": float(p["min_interval_s"]),
        "wave_sign": str(p["wave_sign"]),
        "beat": {"mu": float(p["beat_mu"]), "beta": float(p["beat_beta"]), "f_b": float(p["beat_f_b"])},
        "gamma": {
            "a": float(p["gamma_a"]), "b": float(p["gamma_b"]), "sigma": float(p["gamma_sigma"]),
            "scale": float(p["gamma_scale"]), "pareto_scale": float(p["gamma_pareto_scale"]),
        },
        "hr_step": {
            "enabled": bool(p["hr_step_enabled"]),
            "mu_prime": float(p["hr_step_mu_prime"]),
            "l": float(p["hr_step_l"]),
            "tau": float(p["hr_step_tau"]),
        },
        "noise": {
            "enabled": bool(p["noise_enabled"]),
            "alpha": float(p["noise_alpha"]),
            "c": float(p["noise_c"]),
            "sigma2": float(p["noise_sigma2"]),
            "amplitude_rel": float(p["noise_amplitude_rel"]),
            "amplitude_abs": None,
            "mains": {
                "enabled": mains_enabled,
                # The candidate treats freq=None as "random in (0, Nyquist)";
                # the wrapper always sends the concrete schema value.
                "freq": float(p["noise_mains_freq_hz"]),
                "power": float(p["noise_mains_power"]),
            },
        },
        "artifact": {"enabled": False},
        "af_intervals": {"enabled": False},
        "return_arrays": {"clean": True, "noise": True},
        "waves": calibrated_waves(p, modality),
    }


def _finite_array(value: Any, *, field_name: str, n: int) -> np.ndarray:
    try:
        array = np.asarray(value, dtype=float)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"candidate response {field_name} is not numeric") from exc
    if array.ndim != 1 or array.shape[0] != n or not np.all(np.isfinite(array)):
        raise ValueError(
            f"candidate response {field_name} is not a finite 1-D array of length {n}"
        )
    return array


@EngineRegistry.register
class UTUBiosignalAutoEngine(BaseEngine):
    """Auto-reproduced UTU ECG+PPG (paper equations) with calibrated wave parameters."""

    # Pure NumPy/SciPy with a request-local RNG; safe for in-process concurrency.
    requires_subprocess_isolation = False

    @property
    def name(self) -> str:
        return "utu_biosignal_auto"

    @property
    def version(self) -> str:
        # Must match PARAMETERS.json "version".
        return "1.0.0"

    @property
    def modality(self) -> str:
        # Routed in agents/simulator/engine_resolver.py; the existing
        # ecg / ppg / ecg_ppg routes to engines/utu_biosignal are untouched.
        return "ecg_ppg_auto"

    @property
    def description(self) -> str:
        return (
            "UTU synthetic ECG + PPG reproduced from the paper by the auto-discovery "
            "workflow 4 v2 (open_resources), run with the balanced calibrated wave "
            "parameters of 2026-09-08: shared beat intervals -> ecg/ppg (noisy), "
            "*_clean and *_noise at 200 Hz for 30 s"
        )

    # ------------------------------------------------------------------
    def simulate(self, params: dict[str, Any]) -> SimulationResult:
        p = {**_schema_defaults(), **params}
        fs = float(p["sampling_rate_hz"])
        duration_s = float(p["duration_s"])
        n = int(round(duration_s * fs))

        responses: dict[str, dict[str, Any]] = {}
        for modality in MODALITIES:
            response = _candidate.generate(build_request(p, modality))
            if not isinstance(response, dict):
                raise TypeError("candidate generate() must return a JSON object")
            if response.get("modality") != modality or int(response.get("n_samples", -1)) != n:
                raise ValueError(
                    f"candidate response for {modality} has modality={response.get('modality')!r}, "
                    f"n_samples={response.get('n_samples')!r}; expected {modality!r}, {n}"
                )
            responses[modality] = response

        signals: dict[str, np.ndarray] = {}
        for modality, response in responses.items():
            signals[modality] = _finite_array(response["signal"], field_name=f"{modality}.signal", n=n)
            signals[f"{modality}_clean"] = _finite_array(
                response["clean_signal"], field_name=f"{modality}.clean_signal", n=n
            )
            signals[f"{modality}_noise"] = _finite_array(
                response["noise"], field_name=f"{modality}.noise", n=n
            )

        ecg_beats = np.asarray(responses["ecg"]["beat_intervals"], dtype=float)
        ppg_beats = np.asarray(responses["ppg"]["beat_intervals"], dtype=float)
        if not np.array_equal(ecg_beats, ppg_beats):
            raise RuntimeError("ECG and PPG beat intervals differ despite the shared seed")

        time = np.arange(n, dtype=float) / fs

        metadata: dict[str, Any] = {
            "sampling_rate_hz": fs,
            "duration_s": duration_s,
            "n_samples": n,
            "random_seed": int(p["random_seed"]),
            "signal_description": dict(SIGNAL_DESCRIPTION),
            "beat_sharing": (
                "both modalities generated by candidate.generate() with the same seed: "
                "identical beat intervals and identical normalized noise realization "
                "(scaled per channel by noise_amplitude_rel * clean std)"
            ),
            "beat_intervals_s": ecg_beats.tolist(),
            "n_beats_in_window": int(ecg_beats.size),
            # Wave-peak sample indices as the candidate reports them
            # (ECG: P, QRS, T, Q, S; PPG: Sys, Dias).
            "labels": {m: responses[m]["labels"] for m in MODALITIES},
            "noise_level": {m: responses[m]["noise_level"] for m in MODALITIES},
            "candidate_meta": {m: responses[m]["meta"] for m in MODALITIES},
            "reproduction": dict(REPRODUCTION),
            "calibration": dict(CALIBRATION),
        }

        simulation_config = {
            "duration_s": duration_s,
            "sampling_rate_hz": fs,
            "random_seed": int(p["random_seed"]),
            "modalities": list(MODALITIES),
            "wave_sign": str(p["wave_sign"]),
            "noise_enabled": bool(p["noise_enabled"]),
            "hr_step_enabled": bool(p["hr_step_enabled"]),
            "waves": {m: calibrated_waves(p, m) for m in MODALITIES},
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
