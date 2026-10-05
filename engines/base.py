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

    # Versioned multi-axis view.  Legacy engines leave these mappings empty and
    # continue to use ``time`` as their shared coordinate.  External engines
    # populate them from a compiler-owned ResultLayoutContract.
    axes: dict[str, np.ndarray | None] = field(default_factory=dict)
    signal_axes: dict[str, str] = field(default_factory=dict)
    signal_units: dict[str, str] = field(default_factory=dict)
    axis_units: dict[str, str] = field(default_factory=dict)
    primary_axis_id: str | None = None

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

    def __post_init__(self) -> None:
        """Fail closed on ambiguous multi-axis results without affecting legacy engines."""

        if not self.signal_axes and not self.axes:
            return
        if set(self.signal_axes) != set(self.signals):
            raise ValueError("multi-axis result must bind every signal exactly once")
        if set(self.signal_axes.values()) - set(self.axes):
            raise ValueError("multi-axis result references an undeclared axis")
        if self.primary_axis_id is not None and self.primary_axis_id not in self.axes:
            raise ValueError("multi-axis result primary axis is undeclared")
        lengths: dict[str, int] = {}
        for name, values in self.signals.items():
            array = np.asarray(values)
            if array.ndim != 1:
                raise ValueError(f"multi-axis signal {name!r} is not one-dimensional")
            axis_id = self.signal_axes[name]
            previous = lengths.setdefault(axis_id, len(array))
            if previous != len(array):
                raise ValueError(
                    f"signals on axis {axis_id!r} do not share one length"
                )
        for axis_id, coordinate in self.axes.items():
            if coordinate is None:
                continue
            array = np.asarray(coordinate)
            if array.ndim != 1:
                raise ValueError(f"result axis {axis_id!r} is not one-dimensional")
            if axis_id in lengths and len(array) != lengths[axis_id]:
                raise ValueError(
                    f"result axis {axis_id!r} length differs from its signals"
                )
        if self.primary_axis_id is not None:
            primary = self.axes[self.primary_axis_id]
            if primary is not None:
                if self.time is None:
                    self.time = np.asarray(primary)
                elif not np.array_equal(np.asarray(self.time), np.asarray(primary)):
                    raise ValueError("legacy time view differs from the primary axis")

    def coordinate_for(self, signal_name: str) -> np.ndarray | None:
        """Return the declared coordinate for one signal, never a guessed global time."""

        if signal_name not in self.signals:
            raise KeyError(signal_name)
        if self.signal_axes:
            return self.axes[self.signal_axes[signal_name]]
        return self.time

    def signals_on_axis(self, axis_id: str) -> dict[str, np.ndarray]:
        """Select signals bound to one declared axis."""

        if not self.signal_axes:
            if axis_id not in {"time", self.primary_axis_id}:
                return {}
            return dict(self.signals)
        return {
            name: values
            for name, values in self.signals.items()
            if self.signal_axes[name] == axis_id
        }

    def legacy_timeseries_view(self) -> tuple[np.ndarray | None, dict[str, np.ndarray]]:
        """Return only signals that are safe to pair with the legacy ``time`` field."""

        if not self.signal_axes:
            return self.time, dict(self.signals)
        if self.primary_axis_id is None:
            return None, {}
        return self.time, self.signals_on_axis(self.primary_axis_id)

    def save_json(self, path: str | Path) -> Path:
        """Save in post_processor-compatible JSON format.

        One-dimensional signals stay inline. Numeric arrays with ndim>1 or more
        than 250k elements are written to a sibling ``*.arrays.npz`` and the
        JSON keeps a ``__ref`` plus shape. Multi-axis coordinates stay inline
        unless ``save_npz_json`` replaces every array with one companion name.
        """
        path = Path(path)
        path.parent.mkdir(parents=True, exist_ok=True)
        large_arrays: dict[str, np.ndarray] = {}
        document = self._json_document(large_arrays=large_arrays)
        if large_arrays:
            arrays_npz = path.with_suffix(".arrays.npz")
            np.savez_compressed(str(arrays_npz), **large_arrays)
            self.metadata["arrays_npz"] = arrays_npz.name
            document["metadata"]["arrays_npz"] = arrays_npz.name
        self._write_json_atomic(path, document)
        return path

    def _json_document(
        self,
        array_ref: str | None = None,
        large_arrays: dict[str, np.ndarray] | None = None,
    ) -> dict[str, Any]:
        """Build the JSON document.

        With ``array_ref`` set, every array (``time_s``, each signal, each
        declared axis coordinate) is replaced by that string -- the name of the
        companion NPZ that holds the arrays under the same keys (see
        ``save_npz_json``). Otherwise a signal passed in ``large_arrays`` is
        stored there when it is multi-dimensional or longer than 250k samples.
        """
        def arr(values: Any, spill_key: str | None = None) -> Any:
            if array_ref is not None:
                return array_ref
            if (
                spill_key is not None
                and large_arrays is not None
                and isinstance(values, np.ndarray)
                and np.issubdtype(values.dtype, np.number)
                and (values.ndim > 1 or values.size > 250_000)
            ):
                large_arrays[spill_key] = values
                return {
                    "__ref": "npz",
                    "shape": list(values.shape),
                    "dtype": str(values.dtype),
                }
            return values.tolist() if hasattr(values, 'tolist') else values

        output = {
            "metadata": {
                "engine_name": self.engine_name,
                "engine_version": self.engine_version,
                "simulation_timestamp": self.timestamp,
                **self.metadata,
            },
            "patient_config": self.patient_config,
            "simulation_config": self.simulation_config,
            "parameters_used": self.parameters_used,
            "results": {
                "time_s": arr(self.time) if self.time is not None else [],
                "signals": {
                    name: arr(values, spill_key=name)
                    for name, values in self.signals.items()
                },
            },
            "statistics": self.statistics or self._compute_statistics(),
        }
        if self.signal_axes:
            output["results"]["axes"] = {
                name: ([] if values is None else arr(np.asarray(values)))
                for name, values in self.axes.items()
            }
            output["results"]["signal_axes"] = dict(self.signal_axes)
            output["results"]["signal_units"] = dict(self.signal_units)
            output["results"]["axis_units"] = dict(self.axis_units)
            output["results"]["primary_axis_id"] = self.primary_axis_id
            output["results"]["implicit_axes"] = [
                axis_id
                for axis_id, coordinate in self.axes.items()
                if coordinate is None
            ]
        return output

    @staticmethod
    def _write_json_atomic(path: Path, output: dict[str, Any]) -> None:
        # Atomic write: render to a sibling .tmp file then os.replace so a
        # crash mid-write never leaves a half-baked JSON readers can choke on.
        tmp = path.with_suffix(path.suffix + ".tmp")
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(output, f, indent=2, default=str)
        os.replace(tmp, path)

    def save_npz_json(self, path: str | Path) -> Path:
        """Save arrays to ``<stem>.npz`` and everything else to ``<stem>.json``.

        The NPZ is exactly what ``save_npz`` writes (keys: each signal name,
        ``time``, ``__axis__<id>``). The JSON has the ``save_json`` layout
        including ``metadata``, but every array field holds the NPZ file name
        (relative to the JSON's directory) instead of the values. Returns the
        JSON path.
        """
        path = Path(path)
        path.parent.mkdir(parents=True, exist_ok=True)
        json_path = path.with_suffix(".json")
        npz_path = path.with_suffix(".npz")
        self.save_npz(npz_path)
        self._write_json_atomic(json_path, self._json_document(array_ref=npz_path.name))
        return json_path

    def save_npz(self, path: str | Path) -> Path:
        """Save in NPZ format (also post_processor-compatible)."""
        path = Path(path)
        path.parent.mkdir(parents=True, exist_ok=True)

        save_dict = {}
        for name, arr in self.signals.items():
            save_dict[name] = arr
        if self.time is not None:
            save_dict["time"] = self.time

        if self.signal_axes:
            for axis_id, coordinate in self.axes.items():
                if coordinate is not None:
                    save_dict[f"__axis__{axis_id}"] = np.asarray(coordinate)

        save_dict["simulation_config"] = np.array(json.dumps({
            "engine_name": self.engine_name,
            "parameters_used": self.parameters_used,
            "simulation_config": self.simulation_config,
            "patient_config": self.patient_config,
            "result_layout": {
                "signal_axes": self.signal_axes,
                "signal_units": self.signal_units,
                "axis_units": self.axis_units,
                "primary_axis_id": self.primary_axis_id,
                "implicit_axes": [
                    axis_id
                    for axis_id, coordinate in self.axes.items()
                    if coordinate is None
                ],
            },
        }, default=str))

        np.savez_compressed(str(path), **save_dict)
        return path

    def save(self, path: str | Path, format: str = "json") -> Path:
        """Save in specified format. Default JSON for post_processor compat."""
        if format == "json":
            return self.save_json(path)
        elif format == "npz":
            return self.save_npz(path)
        elif format == "npz_json":
            return self.save_npz_json(path)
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

    # When True (and the engine does not require isolation), the batch
    # executor runs candidates in a persistent spawned ProcessPoolExecutor
    # instead of threads. For a pure-Python engine the GIL makes threads
    # serial (mgipsim: 16 sims in 16 threads 7.3 s, in 16 processes 0.6 s).
    execute_in_process_pool: bool = False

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
        # save() returns the file actually written; for "npz_json" that is the
        # JSON sidecar (<filename>.json), next to <filename>.npz.
        result.output_path = str(result.save(out_path, format=output_format))

        return result
