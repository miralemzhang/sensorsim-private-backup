"""Pydantic v2 slot artifact schemas for the post-processor Blackboard.

Each sub-agent exits by writing exactly one of these models into its slot
via a commit tool (Profiler/Diagnostician/Validator/Reporter — replace;
Modifier — append via ``Blackboard.append``).

Grounded in actual engine outputs:
- ``engines/wimusim/engine.py:_flatten_imu_output`` → ``imu_accel`` / ``imu_gyro``
- ``engines/virtualhome/engine.py:_resample_to_grid`` +
  ``engines/virtualhome/sensorization.py`` → ``ambient_motion`` / ``ambient_contact`` /
  ``ambient_power`` (already resampled ``np.uint8`` — NOT events).
- mgipsim model-internal channels (``state_*`` / ``input_*``) → ``internal_state``
  and are filtered out of ``signals_summary`` by the Profiler (rev 3 R4).
"""

from __future__ import annotations

import uuid
from typing import Literal

from pydantic import BaseModel, Field, model_validator


# ── SignalType ─────────────────────────────────────────────────────────────

SignalType = Literal[
    # Continuous biosignals
    "ecg", "heart_rate", "blood_pressure", "spo2",
    "respiration", "temperature", "cgm", "emg",
    # Continuous wearable IMU (wimusim, RealDisp body-worn)
    "imu_accel",        # {imu}_acc_{x|y|z|mag}, m/s^2
    "imu_gyro",         # {imu}_gyro_{x|y|z|mag}, rad/s
    # Binary ambient sensor traces (virtualhome, already resampled uint8)
    "ambient_motion",   # M_<room>
    "ambient_contact",  # D_<obj>_<room>
    "ambient_power",    # A_<obj>_<room>
    # Engine-internal state / inputs — NOT real sensor outputs (mgipsim).
    # Names kept in DataProfile.internal_channels for audit; excluded from
    # signals_summary; never surfaced to Diagnostician/Modifier/Validator.
    "internal_state",
    # Genuinely unrecognized; still gets profiled on the continuous path.
    "other",
]

CONTINUOUS_SIGNAL_TYPES: frozenset[str] = frozenset({
    "ecg", "heart_rate", "blood_pressure", "spo2",
    "respiration", "temperature", "cgm", "emg",
    "imu_accel", "imu_gyro",
})
BINARY_SIGNAL_TYPES: frozenset[str] = frozenset({
    "ambient_motion", "ambient_contact", "ambient_power",
})


# ── Profiler ───────────────────────────────────────────────────────────────

class SignalSummary(BaseModel):
    """One row of ``DataProfile.signals_summary`` — computed once by Profiler,
    read by Diagnostician and Validator as the Fact-Sheet baseline.
    """
    shape: tuple[int, ...]
    dtype: str
    fs: float                              # sampling rate in Hz
    signal_type: SignalType

    # Baseline stats — NaN-safe aggregates. Binary signals reuse mean as
    # duty-cycle fraction; cv_pct is None for binary (meaningless).
    mean: float
    sd: float
    min: float
    max: float
    p5: float
    p50: float
    p95: float
    cv_pct: float | None = None

    # Binary-specific (None for continuous)
    duty_cycle_pct: float | None = None
    events_per_hour: float | None = None
    mean_active_duration_s: float | None = None


class DataProfile(BaseModel):
    """Written by Profiler (replace-commit)."""
    simulation_path: str
    output_format: Literal["npz", "json"]
    signals_summary: dict[str, SignalSummary]        # real sensor channels only
    internal_channels: list[str] = Field(            # mgipsim state_* / input_*
        default_factory=list,                        # names only, no stats
    )
    metadata: dict                                    # everything else from the file
    scenario_narrative: str = ""                      # auto-filled at commit time


# ── Diagnostician ──────────────────────────────────────────────────────────

DeficiencyCategory = Literal[
    "dynamics", "drift", "noise", "artifact", "other",
    # "report_only" is used for ambient_* signals in rev 3 — read-only
    # pass-through, no modifier supported.
    "report_only",
]


class Deficiency(BaseModel):
    """One row of ``RealismReport.deficiencies`` — the unit that Modifier acts on.

    ``id`` is the stable handle used by Orchestrator → Modifier routing; the
    free-text ``evidence`` is for LLM / human display only and may drift as
    the Orchestrator paraphrases.
    """

    id: str = Field(default_factory=lambda: uuid.uuid4().hex[:8])
    signal_name: str
    signal_type: SignalType
    severity: Literal["minor", "moderate", "severe"]
    category: DeficiencyCategory
    evidence: str
    recommended_modification: str
    recommended_params: dict = Field(default_factory=dict)


class RealismReport(BaseModel):
    """Written by Diagnostician (replace-commit). ``revision`` tracks rounds."""

    deficiencies: list[Deficiency]
    summary: str = Field(min_length=40)
    compared_references: list[str] = Field(default_factory=list)

    @model_validator(mode="after")
    def _unique_deficiency_ids(self) -> "RealismReport":
        ids = [d.id for d in self.deficiencies]
        if len(ids) != len(set(ids)):
            raise ValueError("Deficiency.id values must be unique within a RealismReport")
        return self


# ── Modifier ───────────────────────────────────────────────────────────────

ModifierToolName = Literal[
    "add_sensor_noise", "add_signal_drift",
    "add_motion_artifact", "modify_signal_dynamics",
]


class ModificationRecord(BaseModel):
    """One modification. Modifier appends to ``ModificationHistory.records``
    via ``Blackboard.append("modifications", ...)``.
    """

    tool_name: ModifierToolName
    signal_name: str
    target_deficiency_id: str              # must match a live Deficiency.id
    parameters: dict
    summary: str                           # one-line human-readable
    seed: int | None = None


class ModificationHistory(BaseModel):
    """Written by Modifier via ``Blackboard.append`` — one record per dispatch."""

    records: list[ModificationRecord] = Field(default_factory=list)


# ── Validator ──────────────────────────────────────────────────────────────

ValidationVerdict = Literal["GOOD", "IMPROVE_MORE", "FAIL"]


class ValidationReport(BaseModel):
    """Written by Validator (replace-commit)."""

    verdict: ValidationVerdict
    before_after: dict[str, dict]
    remaining_concerns: list[str] = Field(default_factory=list)
    improvement_score: float               # 0.0–1.0
    summary: str = Field(min_length=40)

    @model_validator(mode="after")
    def _fail_requires_concerns(self) -> "ValidationReport":
        if self.verdict == "FAIL" and not self.remaining_concerns:
            raise ValueError("verdict=FAIL requires at least one remaining_concern")
        return self


# ── Reporter ───────────────────────────────────────────────────────────────

class OutputArtifact(BaseModel):
    """Written by Reporter (replace-commit)."""

    output_path: str                       # final .npz / .json
    report_path: str | None = None         # optional rendered report
    format: Literal["npz", "json"]
    modification_count: int
    verdict_at_save: Literal["GOOD", "IMPROVE_MORE"]


# ── Orchestrator intent (validated but NOT slotted) ───────────────────────

DispatchAction = Literal[
    "dispatch_profiler", "dispatch_diagnostician",
    "dispatch_modifier", "dispatch_validator",
    "dispatch_reporter", "finalize",
]


class DispatchIntent(BaseModel):
    """Validated payload for one Orchestrator decision. Not committed to a
    Blackboard slot — appended by dispatch tools directly to ``dispatch_log``.
    """

    action: DispatchAction
    rationale: str = Field(min_length=20)             # why this next
    target_deficiency_id: str | None = None           # required for dispatch_modifier
    finalize_reason: str | None = None                # required for finalize

    @model_validator(mode="after")
    def _targets_match_action(self) -> "DispatchIntent":
        if self.action == "dispatch_modifier" and not self.target_deficiency_id:
            raise ValueError("dispatch_modifier requires target_deficiency_id")
        if self.action == "finalize" and not self.finalize_reason:
            raise ValueError("finalize requires finalize_reason")
        return self
