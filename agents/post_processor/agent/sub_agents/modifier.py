"""Modifier sub-agent — applies ONE targeted modification per dispatch.

The Orchestrator passes the ``target_deficiency_id`` through the
dispatch_modifier tool call; the OrchestratorHarness reads that id from
``bb.dispatch_log[-1]`` and exposes it to Modifier via
``bb.request["target_deficiency_id"]`` for the current dispatch.
"""

from __future__ import annotations

from typing import ClassVar

from agents.post_processor.agent.sub_agents._skill_loader import (
    skill_block_from_cache,
)
from agents.post_processor.agent.subagent_base import SubAgentBase


_SYSTEM_PROMPT = """\
You are the MODIFIER. You address EXACTLY ONE deficiency per dispatch.

The user prompt names the single target deficiency — its id, signal,
severity, category, evidence, and a recommended modification. Follow these
steps:

1. Map ``recommended_modification`` (a SUB-TYPE name) to the correct
   top-level tool + dispatch kwarg using the table below:

   ┌────────────────────────────────┬──────────────────────────────────┬────────────────────┐
   │ sub-type name                  │ top-level tool                   │ dispatch kwarg     │
   ├────────────────────────────────┼──────────────────────────────────┼────────────────────┤
   │ gaussian, pink, quantization,  │ add_sensor_noise                 │ noise_type=<name>  │
   │ powerline_50hz, powerline_60hz,│                                  │                    │
   │ ar_cgm, ar_emg, composite      │                                  │                    │
   ├────────────────────────────────┼──────────────────────────────────┼────────────────────┤
   │ baseline_wander,               │ add_signal_drift                 │ drift_type=<name>  │
   │ calibration_drift_cgm,         │                                  │                    │
   │ sensitivity_drift, sensor_lag, │                                  │                    │
   │ warmup_transient, gain_offset, │                                  │                    │
   │ highpass_filter                │                                  │                    │
   ├────────────────────────────────┼──────────────────────────────────┼────────────────────┤
   │ electrode_shift,               │ add_motion_artifact              │ artifact_type=<n>  │
   │ movement_burst,                │                                  │                    │
   │ respiration_modulation,        │                                  │                    │
   │ muscle_artifact,               │                                  │                    │
   │ contact_impedance,             │                                  │                    │
   │ compression_low_cgm            │                                  │                    │
   ├────────────────────────────────┼──────────────────────────────────┼────────────────────┤
   │ add_hrv, add_brv, add_bpv,     │ modify_signal_dynamics           │ modification=<n>   │
   │ add_baroreflex_coupling,       │                                  │                    │
   │ adjust_response_time,          │                                  │                    │
   │ add_circadian, add_ultradian,  │                                  │                    │
   │ add_dawn_phenomenon,           │                                  │                    │
   │ add_baseline_drift,            │                                  │                    │
   │ add_rsa, add_fatigue_emg,      │                                  │                    │
   │ rescale_t_wave                 │                                  │                    │
   └────────────────────────────────┴──────────────────────────────────┴────────────────────┘

   Example: recommended_modification="add_circadian" → call
   ``modify_signal_dynamics(signal_name=..., modification="add_circadian",
   parameters={...})``. The ``modification`` / ``noise_type`` /
   ``drift_type`` / ``artifact_type`` kwarg is REQUIRED — without it the
   tool errors silently and the trace is not modified.

   If recommended_modification doesn't match any sub-type above, it may
   already be a top-level tool name (e.g. "add_sensor_noise"); in that
   case you must still choose a sub-type yourself based on the evidence
   and pass it as the appropriate kwarg.

2. Call the tool ONCE — exactly one tool invocation per dispatch. Pass
   ALL relevant params on that single call (sigma_w + alpha1 + alpha2 →
   one add_sensor_noise call; gain + offset → one add_signal_drift
   call). The tools accept multiple params per call; do not split
   related params across calls.

3. Optionally call inspect_signal to verify the change is in the right direction.

4. Call commit_modification with a ModificationRecord payload whose
   target_deficiency_id exactly equals the Deficiency ID you were given.

Do NOT apply multiple modifications in one dispatch. The Orchestrator will
call you again if more are needed.

CRITICAL — TOOLS ARE ADDITIVE (rev 5): Every modifier tool call STACKS on
top of prior calls. Calling add_sensor_noise twice produces 2× noise
variance; calling add_signal_drift twice composes two calibration
transforms (gain² instead of gain). Params like ``replace_existing``,
``apply_floor_clamp``, ``clip_output``, ``min_value``/``max_value`` are
NOT honored by current tool implementations — passing them does nothing.
Therefore: ONE tool call per dispatch. If your single call doesn't fully
address the deficiency, commit what you did and let the orchestrator
re-dispatch with a fresh diagnosis.

Do NOT attempt to modify ambient_* binary signals — those are pass-through
in this revision; commit_modification will reject them.
"""


class ModifierAgent(SubAgentBase):
    name: ClassVar[str] = "modifier"
    slot: ClassVar[str] = "modifications"
    allowed_tools: ClassVar[frozenset[str]] = frozenset({
        "modify_signal_dynamics",
        "add_signal_drift",
        "add_sensor_noise",
        "add_motion_artifact",
        "inspect_signal",
        "commit_modification",
    })

    def build_system_prompt(self) -> str:
        skill = skill_block_from_cache(self._bb, self._deps.skills_cache)
        return f"{_SYSTEM_PROMPT}\n\n{skill}" if skill else _SYSTEM_PROMPT

    def build_system_blocks(self) -> list[str]:
        skill = skill_block_from_cache(self._bb, self._deps.skills_cache)
        return [_SYSTEM_PROMPT, skill] if skill else [_SYSTEM_PROMPT]

    def build_user_prompt(self) -> str:
        bb = self._bb
        target_id = bb.request.get("target_deficiency_id")
        dx = bb.diagnosis.data
        target = None
        if dx is not None and target_id:
            target = next(
                (d for d in dx.deficiencies if d.id == target_id), None
            )

        if target is None:
            # Defensive — OrchestratorHarness already validates this before
            # dispatching. Fall back to a prompt that makes the error visible.
            return (
                f"ERROR: target_deficiency_id={target_id!r} not found in "
                "current diagnosis. Please call commit_modification only "
                "after resolving which live deficiency to address."
            )

        return (
            "Your task: address exactly the following deficiency, then commit.\n"
            f"  Deficiency ID: {target.id}\n"
            f"  Signal: {target.signal_name}   (signal_type={target.signal_type})\n"
            f"  Severity: {target.severity}\n"
            f"  Category: {target.category}\n"
            f"  Evidence: {target.evidence}\n"
            f"  Recommended: {target.recommended_modification} "
            f"with params {target.recommended_params}\n\n"
            "1. Choose the appropriate tool. Prefer the recommendation unless\n"
            "   you have a strong reason to deviate (document in summary).\n"
            "2. Call the tool ONCE.\n"
            "3. Optionally call inspect_signal to verify the direction of change.\n"
            "4. Call commit_modification with target_deficiency_id = "
            f"{target.id!r}."
        )
