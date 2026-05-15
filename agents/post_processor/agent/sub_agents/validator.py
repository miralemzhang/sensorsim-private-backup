"""Validator sub-agent — adversarial audit of the Modifier's output.

Two prompt variants branch in Python (not LLM), gated on whether any
modification was actually applied (R3 fix — prevents AttributeError when
``bb.modifications.data is None`` in pass-through mode).
"""

from __future__ import annotations

from typing import ClassVar

from agents.post_processor.agent.sub_agents._skill_loader import (
    skill_block_from_cache,
)
from agents.post_processor.agent.subagent_base import SubAgentBase


_VALIDATOR_AUDIT_PROMPT = """\
You are the VALIDATOR. Do NOT trust the Modifier — audit its output.
The user prompt lists every signal that was actually modified, along
with its pre-modification baseline drawn from the committed Profile.

For each listed signal:
  1. Call inspect_signal(signal_name) to get current (post-modification) stats.
     The tool reads signal_type from bb.profile automatically.
  2. Call compare_reference(signal_name) to re-check against real-world refs.
  3. Populate before_after[signal_name] with both sides, keyed by the same
     field names used in SignalSummary (mean/sd/cv_pct/p5/p50/p95 for
     continuous, duty_cycle_pct/events_per_hour for binary).
  4. Judge whether each prior deficiency is now resolved, partially resolved,
     or unchanged.

Final verdict (exactly one):
  GOOD          — ≥80% of flagged deficiencies resolved by post-processor
                  tools, no new severe issues, AND any remaining out-of-band
                  metrics are engine-side issues (mean glucose, GMI, TIR
                  driven by simulator scenario parameters) that no available
                  modifier tool can address.
  IMPROVE_MORE  — progress made but ≥1 moderate/severe deficiency remains
                  AND a post-processor tool exists that could plausibly
                  address it (i.e., the modifier just didn't pick the right
                  tool or parameters this round).
  FAIL          — physiologically impossible result (NaN, infinite, sustained
                  values outside [35, 600] mg/dL for CGM, etc.) or signal
                  destroyed by modifications. Mismatched scenario semantics
                  (e.g., "HbA1c 7% narrative + GMI 10% trace") is NOT a FAIL
                  — that's an engine-side / scenario-side mismatch the
                  post-processor cannot fix. Return GOOD with the mismatch
                  documented in remaining_concerns.

Populate remaining_concerns with specific evidence strings for anything not
resolved. If modifications were good, return GOOD even if some cohort-band
deviations remain — those are real engine-output characteristics, not
post-processor failures. Do not invent concerns.
"""


_VALIDATOR_PASSTHROUGH_PROMPT = """\
No modifications were attempted on this run. Channels: {channels}.
This happens either (a) in ambient-only (virtualhome) runs where modifier
support is deferred to Future Work, or (b) when Diagnostician found nothing
actionable. Call commit_validation with:
  verdict="GOOD"
  improvement_score=1.0
  before_after={{}}
  remaining_concerns=[]
  summary="No modifications performed; pass-through mode."
Do NOT inspect or compare; there is nothing to audit.
"""


class ValidatorAgent(SubAgentBase):
    name: ClassVar[str] = "validator"
    slot: ClassVar[str] = "validation"
    allowed_tools: ClassVar[frozenset[str]] = frozenset({
        "inspect_signal",
        "compare_reference",
        "commit_validation",
    })

    def build_system_prompt(self) -> str:
        # Audit-prompt is the canonical system prompt; the pass-through
        # guidance lives in the user prompt when applicable.
        skill = skill_block_from_cache(self._bb, self._deps.skills_cache)
        return (
            f"{_VALIDATOR_AUDIT_PROMPT}\n\n{skill}"
            if skill else _VALIDATOR_AUDIT_PROMPT
        )

    def build_system_blocks(self) -> list[str]:
        skill = skill_block_from_cache(self._bb, self._deps.skills_cache)
        return [_VALIDATOR_AUDIT_PROMPT, skill] if skill else [_VALIDATOR_AUDIT_PROMPT]

    def build_user_prompt(self) -> str:
        bb = self._bb
        profile = bb.profile.data   # guaranteed by structural rule #4
        mods = bb.modifications.data.records if bb.modifications.data else []
        modified_signals = [m.signal_name for m in mods]

        if not mods:
            channels = ", ".join(profile.signals_summary.keys()) if profile else "(none)"
            return _VALIDATOR_PASSTHROUGH_PROMPT.format(channels=channels)

        sections = []
        for name in sorted(set(modified_signals)):
            summary = profile.signals_summary.get(name) if profile else None
            if summary is None:
                sections.append(
                    f"Signal: {name}\n  Baseline: (not found in profile)"
                )
                continue
            baseline = summary.model_dump(exclude={"shape", "dtype"})
            sections.append(
                f"Signal: {name}\n  Baseline (from Profile): {baseline}"
            )

        diagnosis = bb.diagnosis.data
        diag_json = diagnosis.model_dump_json(indent=2) if diagnosis else "{}"
        return (
            "Modified signals to audit:\n\n"
            + "\n\n".join(sections)
            + "\n\nCurrent Diagnosis:\n"
            + diag_json
            + "\n\nCall commit_validation once your audit is complete."
        )
