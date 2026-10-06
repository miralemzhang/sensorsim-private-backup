"""BaseEngine ABC and SimulationResult dataclass for unified simulation interface."""

from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
import json
import os
import uuid
import warnings
import numpy as np
from datetime import datetime, timezone


DEFAULT_OUTPUT_DIR = Path(__file__).resolve().parent.parent / "simulated_result"


@dataclass
class SimulationResult:
    """Unified result format compatible with post_processor agent."""

    # Core data
    signals: dict[str, np.ndarray]
    time: np.ndarray | None = None

    # Metadata
    metadata: dict[str, Any] = field(default_factory=dict)
    patient_config: dict[str, Any] = field(default_factory=dict)
    simulation_config: dict[str, Any] = field(default_factory=dict)
    parameters_used: dict[str, Any] = field(default_factory=dict)
    statistics: dict[str, dict[str, float]] = field(default_factory=dict)

    # Provenance
    engine_name: str = ""
    engine_version: str = ""
    timestamp: str = field(
        default_factory=lambda: datetime.now(timezone.utc).isoformat()
    )
    # Set by BaseEngine.run() to the actual file the result was saved to.
    # None if the engine was invoked via simulate() directly without
    # persisting to disk. Callers route by ``result.output_path`` instead
    # of re-globbing the directory (which is racy under concurrent execution).
    output_path: str | None = None

    def save_json(self, path: str | Path) -> Path:
        """Save in post_processor-compatible JSON format.

        1-D overview channels stay inline. Arrays with ndim>1 or more than
        250k elements are written to a sibling ``*.arrays.npz`` so HD grids
        and joint-angle matrices do not explode the JSON.
        """
        path = Path(path)
        path.parent.mkdir(parents=True, exist_ok=True)

        json_signals: dict[str, Any] = {}
        large_arrays: dict[str, np.ndarray] = {}
        for name, arr in self.signals.items():
            if (
                isinstance(arr, np.ndarray)
                and np.issubdtype(arr.dtype, np.number)
                and (arr.ndim > 1 or arr.size > 250_000)
            ):
                large_arrays[name] = arr
                json_signals[name] = {
                    "__ref": "npz",
                    "shape": list(arr.shape),
                    "dtype": str(arr.dtype),
                }
            elif hasattr(arr, "tolist"):
                json_signals[name] = arr.tolist()
            else:
                json_signals[name] = arr

        arrays_npz = None
        if large_arrays:
            arrays_npz = path.with_suffix(".arrays.npz")
            np.savez_compressed(str(arrays_npz), **large_arrays)

        metadata = {
            "engine_name": self.engine_name,
            "engine_version": self.engine_version,
            "simulation_timestamp": self.timestamp,
            **self.metadata,
        }
        if arrays_npz is not None:
            self.metadata["arrays_npz"] = arrays_npz.name
            metadata["arrays_npz"] = arrays_npz.name

        output = {
            "metadata": metadata,
            "patient_config": self.patient_config,
            "simulation_config": self.simulation_config,
            "parameters_used": self.parameters_used,
            "results": {
                "time_s": self.time.tolist() if self.time is not None else [],
                "signals": json_signals,
            },
            "statistics": self.statistics or self._compute_statistics(),
        }

        # Atomic write: render to a sibling .tmp file then os.replace so a
        # crash mid-write never leaves a half-baked JSON readers can choke on.
        tmp = path.with_suffix(path.suffix + ".tmp")
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(output, f, indent=2, default=str)
        os.replace(tmp, path)
        return path

    def save_npz(self, path: str | Path) -> Path:
        """Save in NPZ format (also post_processor-compatible)."""
        path = Path(path)
        path.parent.mkdir(parents=True, exist_ok=True)

        save_dict = {}
        for name, arr in self.signals.items():
            save_dict[name] = arr
        if self.time is not None:
            save_dict["time"] = self.time

        save_dict["simulation_config"] = np.array(json.dumps({
            "engine_name": self.engine_name,
            "parameters_used": self.parameters_used,
            "simulation_config": self.simulation_config,
            "patient_config": self.patient_config,
        }, default=str))

        np.savez_compressed(str(path), **save_dict)
        return path

    def save(self, path: str | Path, format: str = "json") -> Path:
        """Save in specified format. Default JSON for post_processor compat."""
        if format == "json":
            return self.save_json(path)
        elif format == "npz":
            return self.save_npz(path)
        else:
            raise ValueError(f"Unsupported format: {format}")

    def _compute_statistics(self) -> dict:
        stats = {}
        for name, arr in self.signals.items():
            if isinstance(arr, np.ndarray) and np.issubdtype(arr.dtype, np.number):
                flat = arr.flatten()
                stats[name] = {
                    "min": float(np.nanmin(flat)),
                    "max": float(np.nanmax(flat)),
                    "mean": float(np.nanmean(flat)),
                    "std": float(np.nanstd(flat)),
                }
        return stats


class BaseEngine(ABC):
    """Abstract base class for all simulation engines."""

    # When True, the batch executor must run each candidate in its own
    # subprocess (ProcessPoolExecutor) instead of asyncio.to_thread. Set
    # this for engines whose native code is not thread-safe — e.g. shared
    # C++ state, os.chdir on a global working dir, or non-reentrant
    # library globals. Defaults False so pure-Python engines keep cheap
    # in-process concurrency.
    requires_subprocess_isolation: bool = False

    @property
    @abstractmethod
    def name(self) -> str:
        """Unique engine identifier (e.g. 'neuromotion', 'pulse', 'mgipsim')."""

    @property
    @abstractmethod
    def version(self) -> str:
        """Engine version string."""

    @property
    @abstractmethod
    def modality(self) -> str:
        """Signal modality (e.g. 'emg', 'ecg_vitals', 'cgm')."""

    @property
    @abstractmethod
    def description(self) -> str:
        """One-line engine description."""

    @abstractmethod
    def simulate(self, params: dict[str, Any]) -> SimulationResult:
        """Run simulation with given parameters. Returns unified result."""

    def get_parameters_schema(self) -> dict:
        """Load PARAMETERS.json for this engine."""
        params_file = Path(__file__).parent / self.name / "PARAMETERS.json"
        with open(params_file, "r", encoding="utf-8") as f:
            return json.load(f)

    def validate_params(self, params: dict[str, Any]) -> dict[str, Any]:
        """Three-stage validation against PARAMETERS.json."""
        schema = self.get_parameters_schema()
        validated = {}

        for key, spec in schema.get("parameters", {}).items():
            if key in params:
                value = params[key]
                # Stage 1: Type coercion
                value = self._coerce_type(value, spec["type"])
                # Stage 2: Range/options validation
                self._validate_constraints(key, value, spec)
                # Stage 3: Dependency check
                if "depends_on" in spec:
                    dep_key, dep_val = next(iter(spec["depends_on"].items()))
                    if params.get(dep_key) != dep_val:
                        continue
                validated[key] = value
            elif "default" in spec and spec["default"] is not None:
                validated[key] = spec["default"]
            elif spec.get("priority") == "always_set":
                # `ignored_when` overrides `always_set`: when the gate condition
                # is satisfied (e.g. preset-patient path setting patient_names),
                # the sampler legitimately omits this param and it is not required.
                if self._ignored_when_satisfied(spec, params):
                    continue
                raise ValueError(
                    f"Required parameter '{key}' missing. "
                    f"Description: {spec['description']}"
                )

        # Warn about unknown params
        unknown = set(params.keys()) - set(schema.get("parameters", {}).keys())
        if unknown:
            warnings.warn(f"Unknown parameters for {self.name}: {unknown}")

        return validated

    @staticmethod
    def _ignored_when_satisfied(spec: dict[str, Any], params: dict[str, Any]) -> bool:
        """Return True if any `ignored_when` gate on `spec` is satisfied.

        Sentinel handling matches the schema convention used in PARAMETERS.json
        and the dependency-graph builder in agents/simulator/sampling/constraints.py:

            "not_null"  -> gate value is meaningfully set (not None / not empty list/str/dict)
            "null"      -> gate value is unset (None or empty list/str/dict)
            other       -> literal equality

        Multiple keys in `ignored_when` are OR'd: any one satisfied → param is ignored.
        """
        iw = spec.get("ignored_when") or {}
        for gate_key, sentinel in iw.items():
            gate_val = params.get(gate_key)
            if sentinel == "not_null":
                is_set = gate_val is not None and not (
                    isinstance(gate_val, (list, tuple, dict, str)) and len(gate_val) == 0
                )
                if is_set:
                    return True
            elif sentinel == "null":
                is_unset = gate_val is None or (
                    isinstance(gate_val, (list, tuple, dict, str)) and len(gate_val) == 0
                )
                if is_unset:
                    return True
            else:
                if gate_val == sentinel:
                    return True
        return False

    @staticmethod
    def _coerce_bool(value):
        """Parse booleans correctly from strings, ints, or native bools."""
        if isinstance(value, bool):
            return value
        if isinstance(value, str):
            return value.lower() not in ("false", "0", "no", "")
        return bool(value)

    def _coerce_type(self, value, type_str):
        """Coerce value to the expected type."""
        if type_str == "bool":
            return self._coerce_bool(value)
        coercions = {
            "float": float, "int": int, "string": str,
        }
        if type_str in coercions:
            return coercions[type_str](value)
        return value

    def _validate_constraints(self, key, value, spec):
        """Validate range and options constraints for scalars and arrays."""
        if "range" in spec:
            lo, hi = spec["range"]
            if isinstance(value, (int, float)):
                if not (lo <= value <= hi):
                    raise ValueError(
                        f"Parameter '{key}' value {value} out of range [{lo}, {hi}]"
                    )
            elif isinstance(value, list):
                for i, item in enumerate(value):
                    if isinstance(item, (int, float)) and not (lo <= item <= hi):
                        raise ValueError(
                            f"Parameter '{key}[{i}]' value {item} out of range [{lo}, {hi}]"
                        )
        if "options" in spec:
            if isinstance(value, str):
                if value not in spec["options"]:
                    raise ValueError(
                        f"Parameter '{key}' value '{value}' not in {spec['options']}"
                    )
            elif isinstance(value, list):
                for i, item in enumerate(value):
                    if isinstance(item, str) and item not in spec["options"]:
                        raise ValueError(
                            f"Parameter '{key}[{i}]' value '{item}' not in {spec['options']}"
                        )

    def run(
        self,
        params: dict[str, Any],
        output_dir: str | Path | None = None,
        output_format: str = "json",
        extra_metadata: dict[str, Any] | None = None,
    ) -> SimulationResult:
        """Validate params, simulate, save result. Main entry point."""
        validated = self.validate_params(params)
        result = self.simulate(validated)

        if extra_metadata:
            result.metadata.update(extra_metadata)

        out_dir = Path(output_dir) if output_dir else DEFAULT_OUTPUT_DIR
        out_dir.mkdir(parents=True, exist_ok=True)

        # Microsecond-resolution timestamp + 6-hex uuid suffix. Concurrent
        # asyncio.to_thread engine.run() calls (see pipeline/execute.py) can
        # finish within the same wall-clock second; second-resolution
        # timestamps caused two threads to write to the same file, producing
        # interleaved/corrupt JSON. The uuid suffix is paranoia in case two
        # threads also share the same microsecond.
        timestamp = datetime.now().strftime("%Y%m%d_%H%M%S_%f")
        suffix = uuid.uuid4().hex[:6]
        filename = f"{self.name}_{timestamp}_{suffix}"
        out_path = out_dir / f"{filename}.{output_format}"
        result.save(out_path, format=output_format)
        result.output_path = str(out_path)

        return result
