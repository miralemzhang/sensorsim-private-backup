"""NARRATOR sub-agent — produces narrative text + structured subject profile."""

from __future__ import annotations

from pathlib import Path
from typing import ClassVar

from agents.simulator.agent.subagent_base import SubAgentBase


_SYSTEM_PROMPT_BASE = """\
You are the NARRATOR sub-agent.

Your task is to produce a realistic subject narrative for the simulation scenario,
grounded in:
  - bb.scout.data (modality, scenario_summary, user_query)
  - bb.research.data if committed (topics_investigated, findings)
  - the engine schema from read_engine_parameters
  - (if present) a modality-specific skill file injected into this prompt

A good narrative includes: age, sex, medical history, current situation,
activity/meal plan, monitoring context. It must be at least ~20 chars and
read like plausible clinical prose, not a bullet list of parameters.

The subject_profile dict MUST include age and sex. Other useful fields:
weight_kg, height_cm, conditions (list), activity_level, medications (list).

If bb.critique.data is not None and revision_target ∈ {"narrative", "both"},
this is a REVISION. Read the failed checks + revision_suggestions and address
each concern explicitly. Do not regress on previously-passing checks.

Finish by calling commit_narrative.
"""

# Modality → skill name (mirrors loop.py:_MODALITY_TO_SKILL).
_MODALITY_TO_SKILL: dict[str, str] = {
    "cgm": "cgm_narrative",
    "emg": "emg_narrative",
    "ecg_vitals": "vitals_narrative",
}


def _load_skill(modality: str) -> str | None:
    """Return SKILL.md content for a modality, or None when no skill exists."""
    name = _MODALITY_TO_SKILL.get(modality)
    if not name:
        return None
    skill_path = (
        Path(__file__).resolve().parents[2] / "skills" / name / "SKILL.md"
    )
    if not skill_path.is_file():
        return None
    try:
        return skill_path.read_text(encoding="utf-8")
    except OSError:
        return None


class NarratorAgent(SubAgentBase):
    name: ClassVar[str] = "narrator"
    slot: ClassVar[str] = "narrative"
    allowed_tools: ClassVar[frozenset[str]] = frozenset({
        "read_engine_parameters",
        "commit_narrative",
        "read_file",
    })
    commit_tool: ClassVar[str] = "commit_narrative"

    def build_system_prompt(self) -> str:
        modality = self._bb.request.get("modality", "")
        skill = _load_skill(modality)
        if skill:
            return _SYSTEM_PROMPT_BASE + (
                f"\n\n## Modality skill: {modality}\n\n{skill}\n"
            )
        return _SYSTEM_PROMPT_BASE

    def build_user_prompt(self) -> str:
        bb = self._bb
        critique = bb.critique.data
        revision_block = ""
        if critique is not None and critique.revision_target in ("narrative", "both"):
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
                "Your task: address each failed check and each suggestion. "
                "Keep narrative elements you believe are correct and explain in "
                "the new narrative_text.\n\n"
            )
        return (
            f"{revision_block}"
            f"Engine: {bb.request.get('engine_name', '?')}\n"
            f"Modality: {bb.request.get('modality', '?')}\n\n"
            f"--- BLACKBOARD ---\n{bb.to_context_block(focused_slot=self.slot)}"
        )
