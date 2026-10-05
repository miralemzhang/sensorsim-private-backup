"""Shared-beat-interval generation for utu_biosignal_auto.

This is the "common drive" path used by the UTU W4 v2 calibration and by the
notebook ``vis/v4/w4_v2/utu_w4_v2_balanced_tuned_waveforms_10cases.ipynb``:
instead of letting the candidate draw its own beat intervals, the beat-interval
sequence of an existing ``engines/utu_biosignal`` (released-code) simulation is
fed to the frozen candidate's ``build_waveform`` together with the calibrated
wave parameters from ``PARAMETERS.json``.  The result is an auto-pipeline
ECG + PPG pair that shares its drive with the source recording.

Noise (user decision 2026-09-15, option "a"): the candidate's own model-PSD
noise (``candidate.engine.generate_noise``, Eqs 5-6) is added per channel with
parameters mapped from the source recording where a counterpart exists:

* source ``<ch>_noise_name == 'model'``: ``alpha -> alpha``, ``c -> c``,
  ``wn -> sigma2`` (the released code's model PSD is
  ``c * (1/f^alpha) / mean(1/f^alpha) + wn``, the same form as the candidate's
  ``c * (1/f^alpha) / Pbar + sigma2``), ``noise_amplitude -> amplitude_abs``
  (both standardize the realization by its std and multiply by the amplitude;
  the source amplitude is in units of its [0, 1]-normalized clean signal, the
  candidate's in its native units), and the spectral line
  ``point_bool / point_freq / point_value -> mains.enabled / freq / power``
  with ``freq = point_freq * fs/2`` (the source's ``point_freq`` is a fraction
  of the noise source's Nyquist).  Semantic difference kept on record: the
  source *replaces* the PSD bin with ``point_value``, the candidate *adds*
  ``power`` to it.
* source measured-PSD noise (``walking``, ``hand_movement``,
  ``muscle_artifact``, ``baseline_wander``): no counterpart in the candidate
  (it never had that data).  Fallback: candidate model noise with the source
  amplitude only, candidate defaults for alpha / c / sigma2 and no spectral
  line.  Recorded as ``mapping = "measured_fallback_model"``.
* source NSTDB artifacts: not reproducible by the candidate; recorded in the
  metadata as not reproduced.

One ``numpy.random.default_rng(seed)`` (seed = the source ``random_seed``)
draws the ECG noise first and the PPG noise second, mirroring the released
code's single global seed with sequential, independent draws.

Science-wise nothing new happens here: ``candidate.engine.build_waveform``,
``segmentation_labels`` and ``generate_noise`` are called exactly as the
candidate's own ``generate()`` calls them (and as
``postfreeze_evaluation/utu_parameter_calibration_v1.py`` calls
``build_waveform``).  ``generate()`` itself is bypassed only because it has no
input for externally supplied beat intervals.

Library use::

    from engines.utu_biosignal_auto.shared_drive import simulate_shared_drive
    result = simulate_shared_drive(beat_intervals_s, noise=..., noise_seed=...)
    result.save_npz_json("out/utu_biosignal_auto_<suffix>")

Batch use (one auto file per source ``utu_biosignal_*.json``)::

    uv run python -m engines.utu_biosignal_auto.shared_drive \
        --source-dir /work/nvme/bfwz/shared_data/SensorSim_utu/raw_signal \
        --output-dir /work/nvme/bfwz/shared_data/SensorSim_utu_auto/raw_signal
"""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import sys
import time
from pathlib import Path
from typing import Any

import numpy as np

from engines.base import SimulationResult

from .candidate import engine as _candidate
from .engine import (
    CALIBRATION,
    MODALITIES,
    REPRODUCTION,
    UTUBiosignalAutoEngine,
    _schema_defaults,
    calibrated_waves,
)

SOURCE_ENGINE = "utu_biosignal"
SOURCE_PREFIX = SOURCE_ENGINE + "_"
DRIVE_SHARING = (
    "beat intervals taken verbatim from the source utu_biosignal recording "
    "(metadata.generated_beat_intervals_s) and fed to the frozen candidate's "
    "build_waveform; both channels use the same sequence"
)
NOISE_SHARING = (
    "one numpy default_rng(seed) draws the ECG noise first and the PPG noise second "
    "(independent realizations, as in the released code's single global seed)"
)
MEASURED_NOISE_NAMES = ("walking", "hand_movement", "muscle_artifact", "baseline_wander")
SPECTRAL_LINE_NOTE = (
    "source point_value REPLACES the PSD bin at point_freq * (fs/2); the candidate "
    "ADDS mains.power at the bin nearest mains.freq"
)


def _finite_1d(values: Any, name: str) -> np.ndarray:
    array = np.asarray(values, dtype=float)
    if array.ndim != 1 or array.size == 0 or not np.all(np.isfinite(array)):
        raise ValueError(f"{name} must be a non-empty finite 1-D array")
    return array


# ---------------------------------------------------------------------------
# Noise specification
# ---------------------------------------------------------------------------

def candidate_noise_defaults() -> dict[str, float]:
    """alpha / c / sigma2 of the candidate's DEFAULTS (Table II midpoints)."""
    d = _candidate.DEFAULTS["noise"]
    return {"alpha": float(d["alpha"]), "c": float(d["c"]), "sigma2": float(d["sigma2"])}


def noise_spec_from_source(params_used: dict[str, Any], modality: str, fs: float) -> dict[str, Any]:
    """Candidate ``generate_noise`` parameters for one channel, mapped from the
    source ``utu_biosignal`` ``parameters_used`` (see module docstring)."""
    pfx = f"{modality}_"
    enabled = bool(params_used[pfx + "noise_enabled"])
    name = str(params_used[pfx + "noise_name"])
    amplitude = float(params_used[pfx + "noise_amplitude"])
    source_params = {
        k: params_used[pfx + k]
        for k in ("noise_enabled", "noise_name", "noise_amplitude", "noise_alpha", "noise_c", "noise_wn",
                  "noise_point_bool", "noise_point_freq", "noise_point_value")
    }
    artifact = {
        k: params_used[pfx + k]
        for k in ("artifact_bool", "artifact_type", "artifact_amp", "artifact_start", "artifact_length", "artifact_idx")
    }
    spec: dict[str, Any] = {
        "enabled": enabled,
        "source_noise_name": name,
        "source_params": source_params,
        "source_artifact": {**artifact, "reproduced": False,
                            "note": "MIT-BIH NSTDB artifacts are not implemented by the candidate"},
        "notes": [],
    }
    if not enabled:
        spec.update({"mapping": "disabled", "alpha": None, "c": None, "sigma2": None,
                     "amplitude_abs": 0.0, "mains": {"enabled": False, "freq": None, "power": 1.0}})
        return spec
    if name == "model":
        point = bool(params_used[pfx + "noise_point_bool"])
        spec.update({
            "mapping": "model_mapped",
            "alpha": float(params_used[pfx + "noise_alpha"]),
            "c": float(params_used[pfx + "noise_c"]),
            "sigma2": float(params_used[pfx + "noise_wn"]),
            "amplitude_abs": amplitude,
            "mains": {
                "enabled": point,
                "freq": float(params_used[pfx + "noise_point_freq"]) * fs / 2.0,
                "power": float(params_used[pfx + "noise_point_value"]),
            },
        })
        if point:
            spec["notes"].append(SPECTRAL_LINE_NOTE)
        if spec["alpha"] > 0.25 or spec["alpha"] < 0.005:
            spec["notes"].append("source alpha lies outside the candidate's Table II sampling range [0.005, 0.25]; passed through unchanged")
    elif name in MEASURED_NOISE_NAMES:
        spec.update({
            "mapping": "measured_fallback_model",
            **candidate_noise_defaults(),
            "amplitude_abs": amplitude,
            "mains": {"enabled": False, "freq": None, "power": 1.0},
        })
        spec["notes"].append(
            f"source measured-PSD noise '{name}' has no candidate counterpart; candidate model noise "
            "with the source amplitude and candidate default alpha/c/sigma2 is used instead"
        )
    else:
        raise ValueError(f"unknown source noise name {name!r} for {modality}")
    return spec


def _noise_level(clean: np.ndarray, noise: np.ndarray, amplitude_abs: float, enabled: bool) -> dict[str, Any]:
    clean_std = float(np.std(clean))
    noise_std = float(np.std(noise))
    snr_db = (10.0 * math.log10((clean_std ** 2) / (noise_std ** 2))
              if noise_std > 0 and clean_std > 0 else None)
    return {
        "amplitude_abs": amplitude_abs,
        "amplitude_rel_to_clean_std": (amplitude_abs / clean_std) if clean_std > 0 else None,
        "noise_std": noise_std,
        "clean_std": clean_std,
        "snr_db": snr_db,
        "enabled": enabled,
    }


# ---------------------------------------------------------------------------
# Generation
# ---------------------------------------------------------------------------

def simulate_shared_drive(
    beat_intervals_s: Any,
    *,
    params: dict[str, Any] | None = None,
    noise: dict[str, dict[str, Any]] | None = None,
    noise_seed: int | None = None,
    source: dict[str, Any] | None = None,
) -> SimulationResult:
    """ECG + PPG from the calibrated candidate waveform model on the given beat
    intervals, plus optional candidate model-PSD noise per channel.

    ``params``: flat ``utu_biosignal_auto`` parameters (validated against
    PARAMETERS.json; only ``duration_s``, ``sampling_rate_hz``, ``wave_sign`` and
    the 28 wave parameters are used on this path).
    ``noise``: ``{modality: spec}`` as built by ``noise_spec_from_source``
    (``None`` = clean output, noise channels all zero).  ``noise_seed`` seeds the
    single RNG that draws ECG then PPG noise; required when ``noise`` is given.
    ``source``: free-form provenance stored under ``metadata.source``.
    """
    engine = UTUBiosignalAutoEngine()
    p = {**_schema_defaults(), **engine.validate_params(params or {})}
    fs = float(p["sampling_rate_hz"])
    duration_s = float(p["duration_s"])
    wave_sign = str(p["wave_sign"])
    n = int(round(duration_s * fs))

    theta = _finite_1d(beat_intervals_s, "beat_intervals_s")
    if np.any(theta <= 0):
        raise ValueError("beat_intervals_s must be strictly positive")
    if float(np.sum(theta)) < duration_s:
        raise ValueError(
            f"beat intervals cover {float(np.sum(theta)):.3f} s < duration_s={duration_s}"
        )
    if noise is not None:
        if noise_seed is None:
            raise ValueError("noise_seed is required when noise is given")
        if set(noise) != set(MODALITIES):
            raise ValueError(f"noise must have exactly the keys {MODALITIES}")
    rng = np.random.default_rng(int(noise_seed)) if noise is not None else None

    signals: dict[str, np.ndarray] = {}
    labels: dict[str, dict[str, list[int]]] = {}
    waves_used: dict[str, list[dict[str, Any]]] = {}
    noise_level: dict[str, dict[str, Any]] = {}
    noise_record: dict[str, dict[str, Any]] = {}
    time_axis: np.ndarray | None = None
    for modality in MODALITIES:
        waves = calibrated_waves(p, modality)
        wf = _candidate.build_waveform(theta, fs, duration_s, waves, wave_sign)
        if wf["N"] != n:
            raise RuntimeError(f"candidate produced {wf['N']} samples, expected {n}")
        clean = np.asarray(wf["signal"], dtype=float)
        labels[modality] = _candidate.segmentation_labels(
            theta, wf["T_start"], waves, fs, n, wf["flip"]
        )
        waves_used[modality] = waves
        if time_axis is None:
            time_axis = np.asarray(wf["t"], dtype=float)
        elif not np.array_equal(time_axis, wf["t"]):
            raise RuntimeError("candidate time axes differ between modalities")

        if noise is not None and noise[modality]["enabled"]:
            spec = noise[modality]
            nres = _candidate.generate_noise(
                n, fs, alpha=float(spec["alpha"]), c=float(spec["c"]), sigma2=float(spec["sigma2"]),
                amplitude_abs=float(spec["amplitude_abs"]), mains=dict(spec["mains"]), rng=rng,
            )
            noise_arr = np.asarray(nres["noise"], dtype=float)
            amplitude_abs = float(spec["amplitude_abs"])
            enabled = True
            extra = {"Pbar": nres["Pbar"], "mains_freq_used": nres["mains_freq_used"]}
        else:
            noise_arr = np.zeros(n, dtype=float)
            amplitude_abs = 0.0
            enabled = False
            extra = {"Pbar": None, "mains_freq_used": None}
        if not np.all(np.isfinite(noise_arr)) or noise_arr.shape != (n,):
            raise RuntimeError(f"candidate noise for {modality} is not a finite array of length {n}")

        signals[modality] = clean + noise_arr
        signals[f"{modality}_clean"] = clean
        signals[f"{modality}_noise"] = noise_arr
        noise_level[modality] = _noise_level(clean, noise_arr, amplitude_abs, enabled)
        noise_record[modality] = {**(dict(noise[modality]) if noise is not None else {"enabled": False, "mapping": "none"}), **extra}
    assert time_axis is not None

    # Channel order: noisy, clean, noise per modality (ecg first).
    ordered = {}
    for modality in MODALITIES:
        for suffix in ("", "_clean", "_noise"):
            ordered[modality + suffix] = signals[modality + suffix]

    n_in_window = int(np.searchsorted(np.cumsum(theta), duration_s, "right")) + 1
    metadata: dict[str, Any] = {
        "sampling_rate_hz": fs,
        "duration_s": duration_s,
        "n_samples": n,
        "generation_path": "shared_drive",
        "drive_sharing": DRIVE_SHARING,
        "noise_sharing": NOISE_SHARING if noise is not None else "no noise",
        "noise_seed": None if noise_seed is None else int(noise_seed),
        "beat_intervals_s": theta.tolist(),
        "n_beats_supplied": int(theta.size),
        "n_beats_in_window": min(n_in_window, int(theta.size)),
        "wave_sign": wave_sign,
        "labels": labels,
        "noise_level": noise_level,
        "noise": noise_record,
        "signal_description": {
            "ecg": "noisy ECG = ecg_clean + ecg_noise, candidate native units",
            "ecg_clean": "clean ECG from candidate build_waveform with calibrated waves on the shared beat intervals",
            "ecg_noise": "candidate model-PSD noise (Eqs 5-6) with parameters mapped from the source (see metadata.noise.ecg)",
            "ppg": "noisy PPG = ppg_clean + ppg_noise, candidate native units",
            "ppg_clean": "clean PPG from candidate build_waveform with calibrated waves on the shared beat intervals",
            "ppg_noise": "candidate model-PSD noise (Eqs 5-6) with parameters mapped from the source (see metadata.noise.ppg)",
        },
        "reproduction": dict(REPRODUCTION),
        "calibration": dict(CALIBRATION),
        "source": dict(source or {}),
    }
    simulation_config = {
        "duration_s": duration_s,
        "sampling_rate_hz": fs,
        "generation_path": "shared_drive",
        "wave_sign": wave_sign,
        "waves": waves_used,
        "noise_enabled": {m: noise_level[m]["enabled"] for m in MODALITIES},
        "noise_seed": None if noise_seed is None else int(noise_seed),
    }
    parameters_used = {
        k: p[k] for k in p
        if k.startswith(("ecg_wave_", "ppg_wave_")) or k in ("duration_s", "sampling_rate_hz", "wave_sign")
    }
    return SimulationResult(
        signals=ordered,
        time=time_axis,
        metadata=metadata,
        simulation_config=simulation_config,
        parameters_used=parameters_used,
        engine_name=engine.name,
        engine_version=engine.version,
    )


# ---------------------------------------------------------------------------
# Batch driver: one auto file per source utu_biosignal recording
# ---------------------------------------------------------------------------

def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def load_source(json_path: Path) -> tuple[np.ndarray, dict[str, dict[str, Any]], int, dict[str, Any]]:
    """Beat intervals, per-channel noise specs, noise seed and provenance of
    one source utu_biosignal JSON."""
    doc = json.loads(json_path.read_text(encoding="utf-8"))
    md = doc["metadata"]
    if md.get("engine_name") != SOURCE_ENGINE:
        raise ValueError(f"{json_path.name}: engine_name is {md.get('engine_name')!r}, expected {SOURCE_ENGINE!r}")
    theta = _finite_1d(md["generated_beat_intervals_s"], "generated_beat_intervals_s")
    params_used = doc["parameters_used"]
    fs = float(params_used["sampling_rate_hz"])
    noise = {m: noise_spec_from_source(params_used, m, fs) for m in MODALITIES}
    seed = int(params_used["random_seed"])
    provenance = {
        "engine_name": md["engine_name"],
        "engine_version": md.get("engine_version"),
        "json": str(json_path),
        "json_sha256": _sha256(json_path),
        "random_seed": seed,
        "duration_s": md.get("duration_s"),
        "sampling_rate_hz": md.get("sampling_rate_hz"),
        "n_generated_beats": md.get("n_generated_beats"),
        "simulation_timestamp": md.get("simulation_timestamp"),
        "ecg_noise_label": md.get("ecg_noise_label"),
        "ppg_noise_label": md.get("ppg_noise_label"),
        "ecg_artifact_label": md.get("ecg_artifact_label"),
        "ppg_artifact_label": md.get("ppg_artifact_label"),
    }
    return theta, noise, seed, provenance


def auto_stem(source_json: Path) -> str:
    """utu_biosignal_<suffix>.json -> utu_biosignal_auto_<suffix>."""
    stem = source_json.stem
    if not stem.startswith(SOURCE_PREFIX):
        raise ValueError(f"unexpected source file name {source_json.name}")
    return "utu_biosignal_auto_" + stem[len(SOURCE_PREFIX):]


def run_batch(source_dir: Path, output_dir: Path, *, limit: int | None = None, overwrite: bool = False) -> dict[str, int]:
    sources = sorted(source_dir.glob(SOURCE_PREFIX + "*.json"))
    if limit is not None:
        sources = sources[:limit]
    if not sources:
        raise FileNotFoundError(f"no {SOURCE_PREFIX}*.json under {source_dir}")
    output_dir.mkdir(parents=True, exist_ok=True)
    counts = {"sources": len(sources), "written": 0, "skipped_existing": 0, "failed": 0}
    t0 = time.time()
    for i, src in enumerate(sources, 1):
        stem = auto_stem(src)
        target = output_dir / stem
        if not overwrite and target.with_suffix(".json").is_file() and target.with_suffix(".npz").is_file():
            counts["skipped_existing"] += 1
            continue
        try:
            theta, noise, seed, provenance = load_source(src)
            result = simulate_shared_drive(theta, noise=noise, noise_seed=seed, source=provenance)
            result.output_path = str(result.save_npz_json(target))
            counts["written"] += 1
        except Exception as exc:  # noqa: BLE001 - report and continue
            counts["failed"] += 1
            print(f"FAILED {src.name}: {type(exc).__name__}: {exc}", file=sys.stderr)
        if i % 500 == 0 or i == len(sources):
            print(f"  {i}/{len(sources)} done ({time.time() - t0:.0f} s): {counts}", flush=True)
    return counts


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--source-dir", required=True, type=Path, help="directory with utu_biosignal_*.json (+ .npz) source files")
    parser.add_argument("--output-dir", required=True, type=Path, help="directory for utu_biosignal_auto_*.{json,npz}")
    parser.add_argument("--limit", type=int, default=None, help="only process the first N sources (sorted by name)")
    parser.add_argument("--overwrite", action="store_true", help="regenerate files that already exist")
    args = parser.parse_args(argv)
    counts = run_batch(args.source_dir, args.output_dir, limit=args.limit, overwrite=args.overwrite)
    print(json.dumps(counts))
    return 1 if counts["failed"] else 0


if __name__ == "__main__":
    raise SystemExit(main())
