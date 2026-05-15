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
    # ECG routes to ecg_realism (PTB-XL Lead III priors) so amplitudes
    # are directly comparable to Pulse's Lead III output. The other 7
    # Pulse channels route to vitals_realism (VitalDB).
    "ecg":            "ecg_realism",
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

    Legacy path that reads disk via the lru_cache. Prefer
    :func:`skill_block_from_cache` when running inside a full pipeline so
    skill text is byte-stable across the run (cache-friendly).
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


def preload_all_skills() -> dict[str, str]:
    """Read every referenced SKILL.md once, return ``{skill_name: content}``.

    Call this at run start (orchestrator construction) and stash the result on
    ``AgentDeps.skills_cache``. Skills referenced but not present on disk are
    silently omitted.
    """
    out: dict[str, str] = {}
    for skill_name in set(_SIGNAL_TYPE_TO_SKILL.values()):
        content = _read_skill(skill_name)
        if content:
            out[skill_name] = content
    return out


def skill_block_from_cache(bb: "Blackboard", skills_cache: dict[str, str]) -> str:
    """Same shape as :func:`skill_block_for_blackboard` but reads from a
    pre-loaded in-memory cache instead of disk.

    Guarantees byte-stable skill text for the lifetime of the cache dict,
    eliminating the risk of mid-run SKILL.md touches invalidating the prompt
    cache.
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
        content = skills_cache.get(skill_name)
        if not content:
            continue
        seen.add(skill_name)
        blocks.append(f"## Domain skill: {skill_name}\n\n{content}")
    return "\n\n".join(blocks)
