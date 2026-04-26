"""Diagnostician sub-agent — ranks realism deficiencies.

Reads ``bb.profile`` (and optionally ``bb.validation`` for re-diagnosis) and
emits a ``RealismReport`` with each deficiency keyed by a stable
8-hex ``id`` used downstream for Orchestrator → Modifier routing.
"""

from __future__ import annotations

from typing import ClassVar

from agents.post_processor.agent.sub_agents._skill_loader import (
    skill_block_for_blackboard,
)
from agents.post_processor.agent.subagent_base import SubAgentBase


_SYSTEM_PROMPT = """\
You are the DIAGNOSTICIAN. For each channel in bb.profile.data.signals_summary:
  1. If signal_type is "ambient_motion" / "ambient_contact" / "ambient_power":
       • Call compare_reference(signal_name) — the tool routes to its
         binary-analysis branch (duty cycle, events/hour, active-duration).
       • You MAY list deficiencies with category="report_only" for anomalies
         (e.g., 0% duty cycle means sensor never triggered), but the
         recommended_modification field must be an empty string.
       • Do NOT list category ∈ {dynamics, drift, noise, artifact} for ambient_*
         signals — Modifier will reject these in rev 3.
  2. Otherwise (continuous signals):
       • Call compare_reference(signal_name).
       • Identify deficiencies: each must have signal_name, signal_type,
         severity (minor/moderate/severe), category
         (dynamics|drift|noise|artifact|other), evidence (quote from
         compare_reference output), and a recommended_modification.
       • Rank by severity, then by order-of-application guidance:
           DYNAMICS first (HRV, circadian, RSA, dropout).
           DRIFT next (baseline wander, calibration).
           NOISE/ARTIFACT last.
  3. Call commit_diagnosis with a RealismReport payload. Each Deficiency's
     id is filled in automatically by pydantic — do not generate ids yourself.
If prior ModificationHistory shows a modification that addressed a deficiency,
do NOT re-list the same deficiency unless Validator says it's still present.

HARD RULE (rev 5): One Deficiency = one Modifier tool invocation, AND the
modifier tools are ADDITIVE (calling add_sensor_noise twice stacks two
layers of noise; calling add_signal_drift twice composes two calibration
transforms). To avoid signal destruction:

  • recommended_modification must reference exactly one tool from
    {add_sensor_noise, add_signal_drift, add_motion_artifact,
    modify_signal_dynamics}.
  • AGGREGATE same-signal-same-tool concerns into ONE Deficiency. If
    sigma_w AND alpha₁ AND quantization all need add_sensor_noise, emit
    ONE Deficiency targeting add_sensor_noise with all params listed in
    recommended_params — NOT three separate Deficiencies. Same for
    calibration drift (gain + offset together → one add_signal_drift
    Deficiency), and for dynamics ops (one modify_signal_dynamics call
    can do clamp + add_hrv + circadian, not three).
  • Do NOT emit a multi-tool "atomic pipeline rebuild" prescription in a
    single Deficiency — that's the opposite failure mode. One tool, not
    none, not many.
  • Cap: at most 4 Deficiencies per signal in a single diagnosis (one
    per tool category).
"""


class DiagnosticianAgent(SubAgentBase):
    name: ClassVar[str] = "diagnostician"
    slot: ClassVar[str] = "diagnosis"
    allowed_tools: ClassVar[frozenset[str]] = frozenset({
        "inspect_signal",
        "compare_reference",
        "commit_diagnosis",
    })

    def build_system_prompt(self) -> str:
        skill = skill_block_for_blackboard(self._bb)
        return f"{_SYSTEM_PROMPT}\n\n{skill}" if skill else _SYSTEM_PROMPT

    def build_user_prompt(self) -> str:
        context = self._bb.to_context_block(focused_slot="profile")
        # Include prior validator concerns on re-diagnosis runs.
        val = self._bb.validation.data
        revise_note = ""
        if val is not None and val.remaining_concerns:
            revise_note = (
                "\n\nPrior Validator remaining_concerns (focus re-diagnosis here):\n"
                + "\n".join(f"  - {c}" for c in val.remaining_concerns)
            )
        return (
            f"{context}\n\n"
            "Produce a ranked list of realism deficiencies and call "
            "commit_diagnosis."
            f"{revise_note}"
        )
