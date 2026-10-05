"""Data loading tools for simulation output files."""

from __future__ import annotations

import json
import logging
from typing import Any

import numpy as np

from agents.post_processor.agent.signal_type_resolver import classify_signal
from agents.post_processor.agent.tools.base import Tool

logger = logging.getLogger(__name__)


def _inject_cgm_sensor_noise(store: dict[str, Any]) -> list[str]:
    """Apply ``_ar_cgm`` to every CGM channel in the store.

    Real CGM sensors always emit noise on top of the underlying glucose
    physiology; the simulator's deterministic output is unphysical
    without it. Running the Vettoretti AR(2) model unconditionally at
    load makes the noise floor a structural property of the loaded
    signal, not something the diagnostician has to choose to add when
    a trace already lands in cohort band. (Before this hook, in-band
    traces routinely got 0 noise injection because the diagnostician
    saw no deficiency to repair.)

    Returns a list of channel names that were noise-injected, for
    reporting. Backs up pre-noise arrays to ``original_signals`` so
    later modifiers and the reverter see the right baseline.
    """
    from agents.post_processor.agent.tools.signal_modifier import (
        AddSensorNoiseTool, _physiologically_clip, _log_modification,
    )

    signals = store.get("signals") or {}
    if not signals:
        return []

    originals = store.setdefault("original_signals", {})
    fs_meta = store.get("metadata", {}).get("sampling_rate")
    fs = float(fs_meta) if fs_meta else 0.0
    rng = np.random.default_rng()

    injected: list[str] = []
    for name, arr in list(signals.items()):
        if not isinstance(arr, np.ndarray) or arr.ndim != 1 or arr.size == 0:
            continue
        if classify_signal(name) != "cgm":
            continue
        if name not in originals:
            originals[name] = arr.copy()
        try:
            noisy = AddSensorNoiseTool._ar_cgm(arr, None, rng, fs, {})
            noisy = _physiologically_clip(noisy, "cgm")
            signals[name] = noisy
            injected.append(name)
            _log_modification(store, "add_sensor_noise", {
                "signal_name": name, "noise_type": "ar_cgm",
                "snr_db": None, "applied_by": "load_simulation_auto_pass",
            }, summary=(
                f"Auto-applied Vettoretti AR(2) sensor noise to CGM channel "
                f"'{name}' at load time (structural, not diagnostician-driven)."
            ))
        except Exception:
            logger.exception("auto AR(2) injection failed on %s", name)

    return injected


class LoadSimulationTool(Tool):
    """Load simulation output files (.npz or .json) and return structured metadata."""

    name = "load_simulation"
    description = "Load a simulation output file (.npz or .json) and return its structure, metadata, and signal summaries"

    def __init__(self, data_store: dict[str, Any]) -> None:
        self._store = data_store

    @property
    def parameters(self) -> dict[str, Any]:
        return {
            "type": "object",
            "properties": {
                "path": {"type": "string", "description": "Path to .npz or .json simulation output file"},
                "signal_name": {"type": "string", "description": "Optional: load only this specific signal channel"},
            },
            "required": ["path"],
        }

    async def execute(self, path: str, signal_name: str | None = None, **_: Any) -> str:
        from pathlib import Path as P
        fpath = P(path)
        if not fpath.exists():
            return f"Error: File not found: {path}"

        try:
            if fpath.suffix == ".npz":
                return self._load_npz(fpath, signal_name)
            elif fpath.suffix == ".json":
                return self._load_json(fpath, signal_name)
            else:
                return f"Error: Unsupported file format '{fpath.suffix}'. Expected .npz or .json"
        except Exception as e:
            return f"Error loading {path}: {e}"

    def _load_npz(self, path: Any, signal_name: str | None) -> str:
        data = np.load(str(path), allow_pickle=True)

        # Protect original_signals backup before resetting
        old_signals = self._store.get("signals", {})
        old_mods = self._store.get("modification_log", [])
        if old_mods and old_signals:
            originals = self._store.setdefault("original_signals", {})
            for name, arr in old_signals.items():
                if name not in originals and isinstance(arr, np.ndarray):
                    originals[name] = arr.copy()

        # Store in memory
        self._store["source_path"] = str(path)
        self._store["source_format"] = "npz"
        self._store["signals"] = {}
        self._store["modification_log"] = []

        lines = [f"Loaded NPZ file: {path}", f"Arrays: {len(data.files)}", ""]

        for name in sorted(data.files):
            arr = data[name]
            if signal_name and name != signal_name:
                continue
            self._store["signals"][name] = arr.copy() if isinstance(arr, np.ndarray) else arr

            if isinstance(arr, np.ndarray):
                lines.append(f"  {name}:")
                lines.append(f"    Shape: {arr.shape}")
                lines.append(f"    Dtype: {arr.dtype}")
                if arr.size > 0 and np.issubdtype(arr.dtype, np.number):
                    lines.append(f"    Range: [{arr.min():.4f}, {arr.max():.4f}]")
                    lines.append(f"    Mean: {arr.mean():.4f}, Std: {arr.std():.4f}")
            else:
                self._store["signals"][name] = arr
                lines.append(f"  {name}: (non-array data)")
            lines.append("")

        # Look for metadata arrays (includes simulation_config written by save_npz)
        for meta_key in ["simulation_config", "config", "metadata", "params",
                        "patient_config", "sampling_rate", "fs",
                        "parameters_used", "statistics"]:
            if meta_key in data.files:
                val = data[meta_key]
                if isinstance(val, np.ndarray) and val.ndim == 0:
                    val = val.item()
                self._store.setdefault("metadata", {})[meta_key] = val
                lines.append(f"  Metadata [{meta_key}]: {str(val)[:500]}")

        data.close()

        injected = _inject_cgm_sensor_noise(self._store)
        if injected:
            lines.append("")
            lines.append(
                f"Auto-applied AR(2) sensor noise to CGM channel(s): "
                f"{', '.join(injected)}  (structural — real CGM is never noise-free)"
            )
        return "\n".join(lines)

    def _load_json(self, path: Any, signal_name: str | None) -> str:
        with open(str(path), "r", encoding="utf-8") as f:
            raw = json.load(f)

        # Protect original_signals backup before resetting
        old_signals = self._store.get("signals", {})
        old_mods = self._store.get("modification_log", [])
        if old_mods and old_signals:
            originals = self._store.setdefault("original_signals", {})
            for name, arr in old_signals.items():
                if name not in originals and isinstance(arr, np.ndarray):
                    originals[name] = arr.copy()

        self._store["source_path"] = str(path)
        self._store["source_format"] = "json"
        self._store["signals"] = {}
        self._store["modification_log"] = []
        self._store["raw_json"] = raw

        lines = [f"Loaded JSON file: {path}", ""]

        # Handle Pulse Engine format
        signals = raw.get("results", {}).get("signals", raw.get("signals", {}))
        if isinstance(signals, dict):
            for name, sig_data in signals.items():
                if signal_name and name != signal_name:
                    continue
                if isinstance(sig_data, dict):
                    if sig_data.get("__ref") == "npz":
                        npz_name = raw.get("metadata", {}).get("arrays_npz")
                        npz_path = path.parent / npz_name if npz_name else path.with_suffix(".arrays.npz")
                        if npz_path.exists():
                            with np.load(str(npz_path), allow_pickle=False) as pack:
                                if name in pack.files:
                                    arr = pack[name]
                                    self._store["signals"][name] = arr
                                    lines.append(f"  {name}:")
                                    lines.append(f"    Shape: {arr.shape} (from {npz_path.name})")
                                    lines.append(f"    Dtype: {arr.dtype}")
                                    continue
                        lines.append(f"  {name}: missing NPZ ref {npz_path}")
                        continue
                    values = sig_data.get("values", sig_data.get("data", []))
                    arr = np.array(values, dtype=np.float64)
                    self._store["signals"][name] = arr

                    lines.append(f"  {name}:")
                    lines.append(f"    Length: {len(arr)}")
                    if len(arr) > 0:
                        lines.append(f"    Range: [{arr.min():.4f}, {arr.max():.4f}]")
                        lines.append(f"    Mean: {arr.mean():.4f}, Std: {arr.std():.4f}")

                    # Signal-specific metadata
                    unit = sig_data.get("unit", "")
                    fs = sig_data.get("sampling_rate", sig_data.get("fs", ""))
                    if unit:
                        lines.append(f"    Unit: {unit}")
                    if fs:
                        lines.append(f"    Sampling rate: {fs} Hz")
                elif isinstance(sig_data, list):
                    arr = np.array(sig_data, dtype=np.float64)
                    if arr.ndim > 1:
                        lines.append(f"  {name}: WARNING — multi-dimensional signal "
                                     f"shape={arr.shape}, expected 1D. "
                                     f"Use signal_name param to load specific channels.")
                    self._store["signals"][name] = arr
                    lines.append(f"  {name}: array shape={arr.shape}")
                lines.append("")

        # Extract config/metadata
        for meta_key in ["patient_config", "simulation_config", "config", "metadata",
                        "parameters", "parameters_used", "statistics"]:
            if meta_key in raw:
                self._store.setdefault("metadata", {})[meta_key] = raw[meta_key]
                lines.append(f"  Config [{meta_key}]: {json.dumps(raw[meta_key], default=str)[:500]}")

        # Prefer explicit sampling_rate_hz from simulation_config over time_s inference
        sim_cfg = raw.get("simulation_config", {})
        explicit_fs = sim_cfg.get("sampling_rate_hz")
        if explicit_fs:
            self._store.setdefault("metadata", {})["sampling_rate"] = float(explicit_fs)

        # Extract time/sampling info
        # Engine's save_json() writes the key as "time_s"; also accept "time" for
        # backwards compatibility with other exporters.
        results_block = raw.get("results", {})
        time_data = (
            results_block.get("time_s")
            or results_block.get("time")
            or raw.get("time_s")
            or raw.get("time")
        )
        if time_data is not None:
            if isinstance(time_data, list):
                time_arr = np.array(time_data, dtype=np.float64)
                self._store["time"] = time_arr  # Independent of signals — won't be accidentally modified
                if len(time_arr) > 1:
                    dt = np.median(np.diff(time_arr))
                    fs = 1.0 / dt if dt > 0 else 0
                    lines.append(f"  Time: {len(time_arr)} points, dt={dt:.6f}s, fs={fs:.1f} Hz")
                    lines.append(f"  Duration: {time_arr[-1] - time_arr[0]:.2f} s")
                    # Only set inferred fs if no explicit value was provided
                    if not self._store.get("metadata", {}).get("sampling_rate"):
                        self._store.setdefault("metadata", {})["sampling_rate"] = fs

        if not self._store["signals"]:
            lines.append("  Warning: No signal data found in expected format.")
            lines.append(f"  Top-level keys: {list(raw.keys())}")

        injected = _inject_cgm_sensor_noise(self._store)
        if injected:
            lines.append("")
            lines.append(
                f"Auto-applied AR(2) sensor noise to CGM channel(s): "
                f"{', '.join(injected)}  (structural — real CGM is never noise-free)"
            )
        return "\n".join(lines)


class InspectDataTool(Tool):
    """Inspect currently loaded data — list available signals and metadata."""

    name = "inspect_data"
    description = "List all currently loaded signals and metadata from the data store"

    def __init__(self, data_store: dict[str, Any]) -> None:
        self._store = data_store

    @property
    def parameters(self) -> dict[str, Any]:
        return {
            "type": "object",
            "properties": {},
            "required": [],
        }

    async def execute(self, **_: Any) -> str:
        if not self._store.get("signals"):
            return "No data loaded. Use load_simulation first."

        lines = [
            f"Source: {self._store.get('source_path', 'unknown')}",
            f"Format: {self._store.get('source_format', 'unknown')}",
            f"Signals loaded: {len(self._store['signals'])}",
            "",
        ]

        for name, arr in sorted(self._store["signals"].items()):
            if isinstance(arr, np.ndarray):
                lines.append(f"  {name}: shape={arr.shape}, dtype={arr.dtype}")
            else:
                lines.append(f"  {name}: {type(arr).__name__}")

        meta = self._store.get("metadata", {})
        if meta:
            lines.append("")
            lines.append("Metadata:")
            for k, v in meta.items():
                lines.append(f"  {k}: {str(v)[:200]}")

        mod_log = self._store.get("modification_log", [])
        if mod_log:
            lines.append("")
            lines.append(f"Modifications applied: {len(mod_log)}")
            for entry in mod_log[-5:]:
                lines.append(f"  - {entry.get('tool', '?')}: {entry.get('summary', '')}")

        return "\n".join(lines)
