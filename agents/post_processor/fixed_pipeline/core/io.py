"""Deterministic simulation I/O for the fixed pipeline.

This mirrors the parsing/serialization done by
``agent/tools/data_loader.py`` and ``agent/tools/data_saver.py`` with two
deliberate differences:

1. **No auto noise injection.** ``LoadSimulationTool`` runs an *unseeded*
   AR(2) noise pass on every CGM channel at load time. That is convenient
   for the LLM agent but makes results non-reproducible. The fixed pipeline
   needs total control over randomness, so the loader here returns the raw
   simulator signal untouched; AR(2) noise is applied later as an explicit,
   seeded pipeline step.

2. **Plain functions, not async Tools.** The fixed pipeline is a synchronous
   deterministic script, so I/O is exposed as ordinary functions returning a
   ``store`` dict (the same shape the agent uses: ``signals`` / ``metadata``
   / ``time`` / ``original_signals`` / ``modification_log``).
"""

from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import numpy as np


def new_store() -> dict[str, Any]:
    """Return an empty data store with the canonical key shape."""
    return {
        "signals": {},
        "original_signals": {},
        "metadata": {},
        "modification_log": [],
    }


def load_simulation(path: str | Path) -> dict[str, Any]:
    """Load a simulator output file (.json or .npz) into a fresh store.

    Returns the store dict. Raises ``FileNotFoundError`` /
    ``ValueError`` on missing or unsupported files. Does NOT mutate the
    signal (no noise injection) — that is the pipeline's job.
    """
    fpath = Path(path)
    if not fpath.exists():
        raise FileNotFoundError(f"Simulation file not found: {fpath}")
    suffix = fpath.suffix.lower()
    if suffix == ".json":
        return _load_json(fpath)
    if suffix == ".npz":
        return _load_npz(fpath)
    raise ValueError(f"Unsupported format {suffix!r} (expected .json or .npz)")


def _load_json(path: Path) -> dict[str, Any]:
    raw = json.loads(path.read_text(encoding="utf-8"))
    store = new_store()
    store["source_path"] = str(path)
    store["source_format"] = "json"

    # Engine save_json format: results.signals = {name: [...] | {values: [...]}}
    signals = raw.get("results", {}).get("signals", raw.get("signals", {}))
    if isinstance(signals, dict):
        for name, sig in signals.items():
            if isinstance(sig, dict):
                values = sig.get("values", sig.get("data", []))
            else:
                values = sig
            arr = np.asarray(values, dtype=np.float64)
            store["signals"][name] = arr

    # Metadata blocks.
    for key in ("patient_config", "simulation_config", "config", "metadata",
                "parameters", "parameters_used", "statistics"):
        if key in raw:
            store["metadata"][key] = raw[key]

    # Sampling rate: prefer explicit Hz, else infer from the time axis.
    sim_cfg = raw.get("simulation_config", {}) or {}
    explicit_fs = sim_cfg.get("sampling_rate_hz")
    if explicit_fs:
        store["metadata"]["sampling_rate"] = float(explicit_fs)

    results = raw.get("results", {}) or {}
    time_data = (
        results.get("time_s")
        or results.get("time")
        or raw.get("time_s")
        or raw.get("time")
    )
    if isinstance(time_data, list) and time_data:
        time_arr = np.asarray(time_data, dtype=np.float64)
        store["time"] = time_arr
        if len(time_arr) > 1 and not store["metadata"].get("sampling_rate"):
            dt = float(np.median(np.diff(time_arr)))
            store["metadata"]["sampling_rate"] = 1.0 / dt if dt > 0 else 0.0
    return store


def _load_npz(path: Path) -> dict[str, Any]:
    data = np.load(str(path), allow_pickle=True)
    store = new_store()
    store["source_path"] = str(path)
    store["source_format"] = "npz"

    meta_keys = {
        "simulation_config", "config", "metadata", "params", "patient_config",
        "sampling_rate", "fs", "parameters_used", "statistics", "provenance",
        "modification_log",
    }
    for name in data.files:
        if name == "time":
            store["time"] = np.asarray(data[name], dtype=np.float64)
            continue
        if name in meta_keys:
            val = data[name]
            if isinstance(val, np.ndarray) and val.ndim == 0:
                val = val.item()
            # JSON-encoded metadata strings are decoded back to objects.
            if isinstance(val, str):
                try:
                    val = json.loads(val)
                except (json.JSONDecodeError, ValueError):
                    pass
            store["metadata"][name] = val
            continue
        if name.startswith("original_"):
            continue  # don't treat a prior run's backup as a live channel
        arr = data[name]
        if isinstance(arr, np.ndarray):
            store["signals"][name] = arr.copy()
    data.close()

    # Resolve sampling rate from metadata or the time axis.
    sim_cfg = store["metadata"].get("simulation_config", {}) or {}
    if isinstance(sim_cfg, dict) and sim_cfg.get("sampling_rate_hz"):
        store["metadata"]["sampling_rate"] = float(sim_cfg["sampling_rate_hz"])
    elif "time" in store and len(store["time"]) > 1 and not store["metadata"].get("sampling_rate"):
        dt = float(np.median(np.diff(store["time"])))
        store["metadata"]["sampling_rate"] = 1.0 / dt if dt > 0 else 0.0
    return store


def save_processed(
    store: dict[str, Any],
    output_path: str | Path,
    fmt: str = "npz",
    include_original: bool = True,
    extra_provenance: dict | None = None,
) -> str:
    """Write the processed store to ``output_path`` (.npz and/or .json).

    Mirrors ``data_saver.SaveProcessedTool`` so the output is readable by the
    same downstream consumers. Returns the canonical written path.
    """
    out = Path(output_path)
    out.parent.mkdir(parents=True, exist_ok=True)
    written: list[str] = []

    if fmt in ("npz", "both"):
        npz_path = out if out.suffix == ".npz" else out.with_suffix(".npz")
        _save_npz(store, npz_path, include_original, extra_provenance)
        written.append(str(npz_path))
    if fmt in ("json", "both"):
        json_path = out if out.suffix == ".json" else out.with_suffix(".json")
        _save_json(store, json_path, include_original, extra_provenance)
        written.append(str(json_path))
    if not written:
        raise ValueError(f"Unknown format {fmt!r} (expected npz | json | both)")
    return written[-1]


def _provenance(store: dict, extra: dict | None) -> dict:
    prov = {
        "timestamp": datetime.now(timezone.utc).isoformat(),
        "pipeline": "fixed_pipeline",
        "source_file": store.get("source_path", "unknown"),
        "numpy_version": np.__version__,
    }
    if extra:
        prov.update(extra)
    return prov


def _save_npz(store, path: Path, include_original: bool, extra: dict | None) -> None:
    save_dict: dict[str, Any] = {}
    for name, arr in store.get("signals", {}).items():
        if isinstance(arr, np.ndarray):
            save_dict[name] = arr
    if include_original:
        for name, arr in store.get("original_signals", {}).items():
            if isinstance(arr, np.ndarray):
                save_dict[f"original_{name}"] = arr
    time_arr = store.get("time")
    if isinstance(time_arr, np.ndarray):
        save_dict["time"] = time_arr
    save_dict["modification_log"] = np.array(
        json.dumps(store.get("modification_log", []), default=str)
    )
    save_dict["simulation_config"] = np.array(
        json.dumps(store.get("metadata", {}), default=str)
    )
    save_dict["provenance"] = np.array(json.dumps(_provenance(store, extra), default=str))
    np.savez_compressed(str(path), **save_dict)


def _save_json(store, path: Path, include_original: bool, extra: dict | None) -> None:
    time_arr = store.get("time")
    time_s = time_arr.tolist() if isinstance(time_arr, np.ndarray) else []
    output: dict[str, Any] = {
        "results": {"time_s": time_s, "signals": {}},
        "provenance": _provenance(store, extra),
        "modification_log": store.get("modification_log", []),
        "simulation_config": store.get("metadata", {}),
    }
    for name, arr in store.get("signals", {}).items():
        if isinstance(arr, np.ndarray):
            output["results"]["signals"][name] = arr.tolist()
    if include_original:
        output["original_signals"] = {
            name: {"values": arr.tolist(), "shape": list(arr.shape), "dtype": str(arr.dtype)}
            for name, arr in store.get("original_signals", {}).items()
            if isinstance(arr, np.ndarray)
        }
    path.write_text(json.dumps(output, indent=2, default=str), encoding="utf-8")
