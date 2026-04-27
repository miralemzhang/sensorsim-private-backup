"""PARAMETERIZER sub-agent — typed engine parameter dict + rationale."""

from __future__ import annotations

from typing import ClassVar

from agents.simulator.agent.subagent_base import SubAgentBase


_SYSTEM_PROMPT = """\
You are the PARAMETERIZER sub-agent.

Your job is to translate the committed narrative + engine schema into a
validated parameter dict, plus a ≥80-char rationale explaining every
non-default parameter.

## Parameter Generation Rules
- Set ALL "always_set" parameters explicitly.
- Set "set_if_mentioned" parameters ONLY if the narrative implies them.
- Leave "advanced" parameters at defaults unless the narrative specifically
  requires them.
- Respect type, range, and option constraints exactly.
- Every non-default parameter must have medical justification in the rationale.
- For range parameters (array[float]), pick values within the range, not at
  extremes unless the narrative warrants extreme values.

## Realism Standards
- Baseline vital signs must be age/sex/BMI-appropriate.
- Meal carb amounts must be within dietary guidelines for the described population.
- Exercise intensities must match the described fitness level.
- Condition severities must match the clinical description (mild/moderate/severe).
- Drug doses must be within standard clinical ranges.
- EMG excitation profiles must match the contraction type and muscle physiology.

## Revision mode (defender)
If bb.critique.data is not None:
  - Read the failed checks and revision_suggestions.
  - Address each concern explicitly in your new rationale.
  - If a concern is factually wrong, explain why and keep your value.
    You are the DEFENDER of physiologically correct params; do not
    blindly change values to appease the critic.

Finish by calling commit_params. The commit tool re-runs pydantic validation
AND engine.validate_params(...) — if either rejects, you will see an error and
must revise inline.
"""


class ParameterizerAgent(SubAgentBase):
    name: ClassVar[str] = "parameterizer"
    slot: ClassVar[str] = "params"
    allowed_tools: ClassVar[frozenset[str]] = frozenset({
        "read_engine_parameters",
        "commit_params",
        "read_file",
    })
    commit_tool: ClassVar[str] = "commit_params"

    def build_system_prompt(self) -> str:
        return _SYSTEM_PROMPT

    def build_user_prompt(self) -> str:
        bb = self._bb
        critique = bb.critique.data
        revision_block = ""
        if critique is not None and critique.revision_target in ("params", "both"):
            failed = "\n".join(
                f"  - {name}: evidence={c.get('evidence', '')}, "
                f"concern={c.get('concern', '')}"
                for name, c in (critique.checklist or {}).items()
                if isinstance(c, dict) and c.get("pass") is False
            ) or "  (no per-check failures listed)"
            revision_block = (
                "--- CRITIQUE FROM PREVIOUS ATTEMPT ---\n"
                f"Verdict: {critique.verdict}\n"
                f"Revision target: {critique.revision_target}\n"
                "Failed checks:\n"
                f"{failed}\n"
                f"Revision suggestions:\n  {critique.revision_suggestions}\n\n"
                "Your task: address each failed check and suggestion. Keep "
                "values you believe are correct and explain the disagreement "
                "in your rationale.\n\n"
            )
        return (
            f"{revision_block}"
            f"Engine: {bb.request.get('engine_name', '?')}\n\n"
            f"--- BLACKBOARD ---\n{bb.to_context_block(focused_slot=self.slot)}"
        )
