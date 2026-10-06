"""Map SensorSim simulator-agent ``final_params`` onto WIMUSimPPDAEngine inputs.

The full simulator agent (Stages 1-7) samples B/P/H/E for the ``wimusim`` engine
against its ``PARAMETERS.json`` (REALDISP schema). Those keys are exactly the
scalars our :mod:`generator` builders consume, plus two structured extras that
only apply to REALDISP topology:

* ``custom_B_overrides`` — per-segment non-uniform skeleton (``PARENT__CHILD`` →
  ``[x,y,z]``). Mutually exclusive with ``body_scale`` (agent nullifies
  ``body_scale`` when this is non-empty).
* ``loose_strap`` — RUA velcro slip flag (+3 cm / +45 deg on the RUA IMU).

Unified skeleton: all three PPDA datasets (realdisp / realworld / mmfit) now
render on realdisp's canonical 19-link skeleton + 19-sensor placement, so the
``PARENT__CHILD`` override keys and the RUA sensor exist for every dataset. The
structured extras therefore apply UNCONDITIONALLY (no per-dataset gating); only
``D`` (motion) is dataset-specific.

This keeps the LLM parameter path faithful to the registered ``wimusim`` engine:
we sample the SAME parameter space, then apply it on top of PPDA's real Dynamics.
"""
from __future__ import annotations

from typing import Any

# Schema defaults (from engines/wimusim/PARAMETERS.json) used to fill any key the
# agent left unset, so the generator always receives a complete param dict.
_SCALAR_DEFAULTS: dict[str, float] = {
    "body_scale": 1.0,
    "placement_perturbation_m": 0.0,
    "placement_perturbation_deg": 0.0,
    "acc_sigma": 0.05,
    "gyro_sigma": 0.05,
    "acc_bias": 0.0,
    "gyro_bias": 0.0,
    "gravity_x": 0.0,
    "gravity_y": 0.0,
    "gravity_z": -9.8,
}


def agent_params_to_generator(final_params: dict[str, Any], dataset: str) -> dict[str, Any]:
    """Convert one agent ``final_params`` dict into generator-ready ``params``.

    ``dataset`` is the PPDA dataset the params will be applied to
    (``realdisp`` / ``realworld`` / ``mmfit``); retained for provenance/logging
    only — the unified 19-link skeleton means the structured extras apply to all.
    """
    p: dict[str, Any] = {}
    for key, default in _SCALAR_DEFAULTS.items():
        val = final_params.get(key)
        p[key] = float(val) if isinstance(val, (int, float)) else float(default)

    p["random_seed"] = int(final_params.get("random_seed") or 0)

    # Structured extras now apply to ALL datasets (unified 19-link skeleton +
    # 19-sensor placement): custom_B_overrides 'PARENT__CHILD' keys and the RUA
    # loose_strap sensor exist for realdisp/realworld/mmfit alike.
    overrides = final_params.get("custom_B_overrides") or {}
    p["custom_B_overrides"] = dict(overrides) if isinstance(overrides, dict) else {}
    p["loose_strap"] = bool(final_params.get("loose_strap") or False)

    # When a non-empty custom_B_overrides is present the agent nullifies
    # body_scale; the generator treats a missing/None body_scale as 1.0, but we
    # normalize here so the recorded params are unambiguous.
    if p["custom_B_overrides"]:
        p["body_scale"] = 1.0
    return p
