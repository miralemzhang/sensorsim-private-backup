"""WIMUSimAutoAddendumEngine -- BaseEngine wrapper around the automatically
reproduced WIMUSim forward simulator, **with-addendum arm**.

The scientific implementation is the candidate delivered by the
SensorSim-auto-discovery **workflow 4, addendum_v2 arm** (Slurm job 21806077,
array 21806077 task 1, discovery job
``discovery_db616f55d85d_bfc5d15ce2e9409ca0f16e1cd183611e``).  The agents
reproduced it from the WIMUSim paper plus the frozen proof-of-concept
convention addendum ``wimusim_addendum_poc_v2.json`` (AD-WIM-01..07), without
access to the released source.  Against the released ``engines/wimusim``
implementation it agrees to ~2e-4 m/s^2 / ~3e-6 rad/s median MAE over 200
cases (see ``PROVENANCE.md``); the paper-only sibling is ``engines/wimusim_auto``.

That candidate lives **untouched** under ``candidate/`` (``engine.py``,
``runner.py``, ``PARAMETERS.json``, ``response.schema.json``,
``discovery_manifest.json``, ``DECISIONS.json``, ``tests/``); every file is
byte-identical to the campaign workspace and its SHA-256 digests are listed in
``PROVENANCE.md``.  Nothing in this module changes the science: it only

* registers the candidate under the SensorSim engine name
  ``wimusim_auto_addendum``,
* feeds the ``BaseEngine``-validated parameter dict to the candidate's own
  ``simulate(params)`` entry point (the same function its file-RPC
  ``runner.py`` calls), and
* converts the candidate's JSON-style response (``time`` + ``signals`` +
  ``metadata`` + ``simulation_config`` [+ ``statistics``]) into a
  ``SimulationResult``, mirroring the legacy time-axis path of the control
  plane's ``ExternalEngineProxy``.

``PARAMETERS.json`` next to this file is the candidate's own schema with two
edits so it satisfies SensorSim's identity and routing checks: the top-level
``engine`` id ``external.wimusim`` -> ``wimusim_auto_addendum`` and the
``modality`` ``wearable_imu`` -> ``wearable_imu_addendum`` (SensorSim maps one
modality string to exactly one engine, and ``wearable_imu`` already routes to
``wimusim_auto``).  The ``parameters`` block is identical to
``candidate/PARAMETERS.json``.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import numpy as np

from engines.base import BaseEngine, SimulationResult
from engines.registry import EngineRegistry

# The candidate is a regular sub-package (it ships its own ``__init__.py``);
# importing it this way keeps ``candidate/engine.py`` unmodified.
from .candidate import engine as _candidate

ENGINE_DIR = Path(__file__).resolve().parent
CANDIDATE_DIR = ENGINE_DIR / "candidate"
RESPONSE_SCHEMA_PATH = CANDIDATE_DIR / "response.schema.json"

# Provenance of the reproduction; the digests are re-checked by
# test/test_wimusim_auto_addendum_engine.py.
REPRODUCTION: dict[str, Any] = {
    "harness": "SensorSim-auto-discovery workflow 4 (claim-ledger paper reproduction)",
    "arm": "addendum_v2",
    "target": "wimusim",
    "paper_sha256": "ec04450d6e4ab8448a0dddc2956a5e69f33564bea0eecf4713769dbdf207497c",
    "addendum": (
        "/u/siruili3ucla/SensorSim-auto-discovery-outputs/attendum_test/"
        "wimusim_addendum_poc_v2.json"
    ),
    "addendum_sha256": "f879b492fbf05593a90cba07d725e9733fbd1d8b74bfe7b1e8fd153eee26f194",
    "campaign_root": (
        "/u/siruili3ucla/SensorSim-auto-discovery-outputs/wimusim/"
        "workflow4-paid-21806077-addendum_v2"
    ),
    "discovery_job_id": "discovery_db616f55d85d_bfc5d15ce2e9409ca0f16e1cd183611e",
    "slurm_job_id": 21806077,
    "array_job_id": 21806077,
    "array_task_id": 1,
    "repository_commit": "7e4646c5286b3869af651ec9d34bde9fbcca38de",
    "model": "claude-opus-4-8",
    "candidate_engine_sha256": (
        "16cac2b553b949678ea6e2119407d83bc3e89905cf43094d766309ebf19217c6"
    ),
    "candidate_parameters_sha256": (
        "1abd9dc75c0dc01b08c045f2dd0ccdd2900713a815b48cc3de36e67940eba1e2"
    ),
}

SIGNAL_DESCRIPTION = {
    "{IMU}_acc_{xyz}": "per-IMU accelerometer axis in the IMU frame, m/s^2 by default "
                       "(candidate Eq. 6; unit switchable via accel_unit)",
    "{IMU}_gyro_{xyz}": "per-IMU gyroscope axis in the IMU frame, rad/s by default "
                        "(candidate Eq. 8; unit switchable via gyro_unit)",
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
class WIMUSimAutoAddendumEngine(BaseEngine):
    """Automatically reproduced WIMUSim forward model, addendum arm (B, D, P, H -> 6-axis IMU)."""

    # Pure NumPy, no global native state: safe for in-process concurrency.
    requires_subprocess_isolation = False

    @property
    def name(self) -> str:
        return "wimusim_auto_addendum"

    @property
    def version(self) -> str:
        # Must match PARAMETERS.json "version" (the candidate's own version).
        return "1.0.0"

    @property
    def modality(self) -> str:
        # Distinct from wimusim_auto's "wearable_imu" so each engine has its
        # own route in agents/simulator/engine_resolver.py.
        return "wearable_imu_addendum"

    @property
    def description(self) -> str:
        return (
            "WIMUSim forward simulator reproduced from the paper plus the frozen "
            "convention addendum by the auto-discovery workflow 4 (addendum arm): "
            "Body/Dynamics/Placement/Hardware -> per-IMU 3-axis accelerometer "
            "(m/s^2) and gyroscope (rad/s)"
        )

    # ------------------------------------------------------------------
    def simulate(self, params: dict[str, Any]) -> SimulationResult:
        # ``BaseEngine.run`` hands over the validated dict (defaults filled
        # for every non-null schema default).  The candidate falls back to its
        # own defaults for empty ``body`` / ``placement`` / ``dynamics`` /
        # ``hardware`` objects.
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
