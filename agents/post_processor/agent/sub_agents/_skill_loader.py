"""Inject domain SKILL.md into post-processor sub-agent system prompts.

Mirrors the simulator NarratorAgent pattern (see
``agents/simulator/agent/sub_agents/narrator.py``). The post-processor has no
explicit ``modality`` request field, so we infer relevant skills from the
``signal_type`` values on ``bb.profile.data.signals_summary`` (committed by
the Profiler before any of the consumer sub-agents run).
"""

from __future__ import annotations

from functools import lru_cache
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from agents.post_processor.agent.blackboard import Blackboard


_SIGNAL_TYPE_TO_SKILL: dict[str, str] = {
    "cgm": "cgm_realism",
    # All 8 Pulse channels share the vitals_realism skill (VitalDB-backed).
    # ECG uses VitalDB Lead II priors; Pulse emits Lead III. Lead-axis
    # mismatch is a known limitation (vitals_realism/SKILL.md §G).
    "ecg":            "vitals_realism",
    "heart_rate":     "vitals_realism",
    "blood_pressure": "vitals_realism",
    "spo2":           "vitals_realism",
    "respiration":    "vitals_realism",
    "tidal_volume":   "vitals_realism",
    "temperature":    "vitals_realism",
}

_SKILLS_ROOT = Path(__file__).resolve().parents[2] / "skills"


@lru_cache(maxsize=8)
def _read_skill(skill_name: str) -> str | None:
    path = _SKILLS_ROOT / skill_name / "SKILL.md"
    if not path.is_file():
        return None
    try:
        return path.read_text(encoding="utf-8")
    except OSError:
        return None


def skill_block_for_blackboard(bb: "Blackboard") -> str:
    """Concatenated SKILL.md blocks for every signal_type present in profile.

    Returns ``""`` when no profile is committed or no relevant skills exist.
    """
    profile = bb.profile.data
    if profile is None:
        return ""
    seen: set[str] = set()
    blocks: list[str] = []
    for summary in profile.signals_summary.values():
        st = str(getattr(summary, "signal_type", ""))
        skill_name = _SIGNAL_TYPE_TO_SKILL.get(st)
        if not skill_name or skill_name in seen:
            continue
        content = _read_skill(skill_name)
        if not content:
            continue
        seen.add(skill_name)
        blocks.append(f"## Domain skill: {skill_name}\n\n{content}")
    return "\n\n".join(blocks)
