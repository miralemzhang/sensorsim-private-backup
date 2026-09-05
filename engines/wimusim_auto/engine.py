"""WIMUSimAutoEngine -- BaseEngine wrapper around the automatically reproduced
WIMUSim forward simulator.

The scientific implementation is the candidate delivered by the
SensorSim-auto-discovery **workflow 4, paper-only arm** (Slurm job 21799003,
array 21798993 task 0, discovery job
``discovery_db616f55d85d_cf97abd658e14cbda268b4b0a1654e31``).  It was written
by the reproduction agents from the WIMUSim paper alone, without access to the
released source, and was the best of the three paper-only repeats against the
released ``engines/wimusim`` implementation (see ``PROVENANCE.md``).

That candidate lives **untouched** under ``candidate/`` (``engine.py``,
``runner.py``, ``PARAMETERS.json``, ``response.schema.json``,
``discovery_manifest.json``, ``DECISIONS.json``, ``tests/``); every file is
byte-identical to the campaign workspace and its SHA-256 digests are listed in
``PROVENANCE.md``.  Nothing in this module changes the science: it only

* registers the candidate under the SensorSim engine name ``wimusim_auto``,
* feeds the ``BaseEngine``-validated parameter dict to the candidate's own
  ``simulate(params)`` entry point (the same function its file-RPC
  ``runner.py`` calls), and
* converts the candidate's JSON-style response (``time`` + ``signals`` +
  ``metadata`` + ``simulation_config``) into a ``SimulationResult``, mirroring
  the legacy time-axis path of the control plane's ``ExternalEngineProxy``.

``PARAMETERS.json`` next to this file is the candidate's own schema with a
single edit -- the top-level ``engine`` id renamed from ``external.wimusim``
to ``wimusim_auto`` so it satisfies SensorSim's identity check.  The candidate
reads its defaults from ``candidate/PARAMETERS.json``, which is the unedited
original, so the two files must keep the same ``parameters`` block.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import numpy as np

from engines.base import BaseEngine, SimulationResult
from engines.registry import EngineRegistry

# The candidate is a regular sub-package (it ships its own ``__init__.py``);
# importing it this way keeps ``candidate/engine.py`` unmodified and lets its
# ``Path(__file__).with_name("PARAMETERS.json")`` resolve to the original file.
from .candidate import engine as _candidate

ENGINE_DIR = Path(__file__).resolve().parent
CANDIDATE_DIR = ENGINE_DIR / "candidate"
RESPONSE_SCHEMA_PATH = CANDIDATE_DIR / "response.schema.json"

# Provenance of the reproduction; the digests are re-checked by
# test/test_wimusim_auto_engine.py.
REPRODUCTION: dict[str, Any] = {
    "harness": "SensorSim-auto-discovery workflow 4 (claim-ledger paper reproduction)",
    "arm": "paper_only",
    "target": "wimusim",
    "paper_sha256": "ec04450d6e4ab8448a0dddc2956a5e69f33564bea0eecf4713769dbdf207497c",
    "campaign_root": (
        "/u/siruili3ucla/SensorSim-auto-discovery-outputs/wimusim/"
        "workflow4-paid-21799003-paper_only"
    ),
    "discovery_job_id": "discovery_db616f55d85d_cf97abd658e14cbda268b4b0a1654e31",
    "slurm_job_id": 21799003,
    "array_job_id": 21798993,
    "array_task_id": 0,
    "repository_commit": "526483fdda11bc6345b64aa014e2c0d20ff550fd",
    "model": "claude-opus-4-8",
    "candidate_engine_sha256": (
        "3fe127f13f86b946af0e6d1f43333a4a3914c455fb6c961a9b441aa5eef73ee7"
    ),
    "candidate_parameters_sha256": (
        "b67dfcc62c2aeaa8115babcc9e34187a5c88908c7e9ee3a22798fc748f9677db"
    ),
}

SIGNAL_DESCRIPTION = {
    "{imu}_acc_{xyz}": "per-IMU accelerometer axis in the IMU frame, m/s^2 "
                       "(candidate Eq. 6; IMU names are lower-cased by the candidate)",
    "{imu}_gyro_{xyz}": "per-IMU gyroscope axis in the IMU frame, rad/s "
                        "(candidate Eq. 8)",
}


def _finite_array(value: Any, *, field_name: str) -> np.ndarray:
    """One-dimensional, non-empty, finite float array (control-plane rule)."""
    try:
        array = np.asarray(value, dtype=float)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"candidate response {field_name} is not numeric") from exc
    if array.ndim != 1 or array.size == 0 or not np.all(np.isfinite(array)):
        raise ValueError(
            f"candidate response {field_name} is not a non-empty finite 1-D array"
        )
    return array


def _validate_against_schema(response: dict[str, Any]) -> None:
    """Check the raw response against the candidate's frozen response schema.

    ``jsonschema`` is present in the SensorSim environment but is not a
    declared dependency of the engines package, so its absence is tolerated;
    the structural checks in ``simulate`` still apply either way.
    """
    try:
        import jsonschema
    except ImportError:  # pragma: no cover - environment without jsonschema
        return
    schema = json.loads(RESPONSE_SCHEMA_PATH.read_text(encoding="utf-8"))
    jsonschema.validate(response, schema)


@EngineRegistry.register
class WIMUSimAutoEngine(BaseEngine):
    """Automatically reproduced WIMUSim forward model (B, D, P, H -> 6-axis IMU)."""

    # Pure NumPy, no global native state: safe for in-process concurrency.
    requires_subprocess_isolation = False

    @property
    def name(self) -> str:
        return "wimusim_auto"

    @property
    def version(self) -> str:
        # Must match PARAMETERS.json "version" (the candidate's own version).
        return "1.0.0"

    @property
    def modality(self) -> str:
        # The candidate's own modality string; routed in
        # agents/simulator/engine_resolver.py.
        return "wearable_imu"

    @property
    def description(self) -> str:
        return (
            "WIMUSim forward simulator reproduced from the paper by the "
            "auto-discovery workflow 4 (paper-only): Body/Dynamics/Placement/"
            "Hardware -> per-IMU 3-axis accelerometer (m/s^2) and gyroscope (rad/s)"
        )

    # ------------------------------------------------------------------
    def simulate(self, params: dict[str, Any]) -> SimulationResult:
        # ``BaseEngine.run`` hands over the validated dict (defaults filled
        # for every non-null schema default).  The candidate treats ``None``
        # as "use my own default", which is why null-default parameters
        # (body, dynamics, placement, hardware, noise_override) may be absent.
        request = dict(params)
        response = _candidate.simulate(request)
        if not isinstance(response, dict):
            raise TypeError("candidate simulate() must return a JSON object")
        _validate_against_schema(response)

        signals_raw = response.get("signals")
        if not isinstance(signals_raw, dict) or not signals_raw:
            raise ValueError("candidate response has no signals")
        signals = {
            str(name): _finite_array(values, field_name=f"signals.{name}")
            for name, values in signals_raw.items()
        }

        time_raw = response.get("time")
        time_axis = (
            None if time_raw is None else _finite_array(time_raw, field_name="time")
        )
        if time_axis is not None and any(
            len(signal) != len(time_axis) for signal in signals.values()
        ):
            raise ValueError("candidate signal length does not match its time axis")

        metadata = dict(response.get("metadata") or {})
        metadata["reproduction"] = dict(REPRODUCTION)
        metadata["signal_description"] = dict(SIGNAL_DESCRIPTION)

        return SimulationResult(
            signals=signals,
            time=time_axis,
            metadata=metadata,
            patient_config=dict(response.get("patient_config") or {}),
            simulation_config=dict(response.get("simulation_config") or {}),
            parameters_used=params,
            statistics=dict(response.get("statistics") or {}),
            engine_name=self.name,
            engine_version=self.version,
        )
