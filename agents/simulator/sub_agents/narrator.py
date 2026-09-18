"""Stage 7b — narrator sub-agent (batched, single LLM call per chunk).

Produces, for each candidate in a chunk, a 3-5 sentence natural-language
paragraph describing its parameters in academic style. The output goes
into the batch blackboard and into the engine output's metadata; it is
**not** written to param_history (only engine parameters live there).

Narration is optional (``batch.narrator_enabled``, default off) and runs
after finalize and before execute (see :mod:`pipeline.narrate`).

Per-engine optional ``SKILL.md`` docs are appended to the system prompt
for modality-specific writing guidance.
"""

from __future__ import annotations

import json
import logging
from pathlib import Path
from typing import Any

from agents.post_processor.agent.tools.registry import ToolRegistry

from agents.simulator.deps import AgentDeps
from agents.simulator.sub_agents.base import CommitTool, SubAgentBase


logger = logging.getLogger(__name__)


# engine_name → skill directory under agents/simulator/skills/
_ENGINE_SKILL_MAP: dict[str, str] = {
    "mgipsim": "cgm_narrative",
    "pulse": "vitals_narrative",
    "neuromotion": "emg_narrative",
    # wimusim / virtualhome / utu_biosignal have no skill — base prompt only.
}


_BASE_SYSTEM_PROMPT = """\
You are the **narrator** sub-agent for a physiological / sensor simulation system.

Your job: turn validated candidate parameter sets into short,
ACADEMIC-style paragraphs describing each scenario in natural language.
You receive a CHUNK of candidates (each with an ``index``) and must
return one paragraph per candidate, keyed by the same ``index``.

Tone and style
--------------
- Read like a "Subjects and Methods" entry in a research paper.
- 3-5 complete sentences per candidate. No bullet lists. No drama / roleplay.
- Mention each important parameter in full-sentence form (duration,
  demographics, conditions, interventions, sampling config).
- Prefer SI units and standard clinical vocabulary.
- Do NOT invent facts that aren't in the parameter set.
- Each paragraph must describe ITS OWN candidate only; do not compare
  candidates with each other.

Example (pulse)
---------------
"This scenario simulated a 68-year-old male with moderate COPD
(severity 0.6) and mild dehydration over a 180-second monitoring window.
Baseline resting heart rate was set to 78 bpm and blood pressure to
128/82 mmHg. A timed exercise action at t=30 s raised intensity to 0.4,
followed by a hemorrhagic event (RightLeg, severity 0.5) at t=90 s."

Call `commit_narratives` once with every paragraph — your only tool and
your only turn.
"""


_COMMIT_SCHEMA = {
    "type": "object",
    "properties": {
        "narratives": {
            "type": "array",
            "description": "One entry per candidate in the chunk, same indices.",
            "items": {
                "type": "object",
                "properties": {
                    "index": {"type": "integer", "description": "Candidate index as given."},
                    "narrative": {
                        "type": "string",
                        "description": "3-5 sentence academic-style paragraph.",
                    },
                },
                "required": ["index", "narrative"],
            },
        },
    },
    "required": ["narratives"],
}


class NarratorAgent(SubAgentBase):
    name = "narrator"
    force_commit = True

    def __init__(
        self,
        deps: AgentDeps,
        *,
        engine_name: str,
        user_query: str,
        candidates: list[tuple[int, dict[str, Any]]],
        skills_dir: Path | None = None,
    ) -> None:
        super().__init__(deps)
        self._engine_name = engine_name
        self._user_query = user_query
        self._candidates = candidates
        # Default to <package>/skills/
        self._skills_dir = skills_dir or (
            Path(__file__).resolve().parents[1] / "skills"
        )

    # ── Prompts ────────────────────────────────────────────────────

    def build_system_prompt(self) -> str:
        skill_name = _ENGINE_SKILL_MAP.get(self._engine_name)
        if skill_name is None:
            return _BASE_SYSTEM_PROMPT
        skill_file = self._skills_dir / skill_name / "SKILL.md"
        if not skill_file.exists():
            logger.debug("Skill file missing for %s: %s", self._engine_name, skill_file)
            return _BASE_SYSTEM_PROMPT
        try:
            extra = skill_file.read_text(encoding="utf-8").strip()
        except Exception as exc:
            logger.warning("Failed to load skill %s: %s", skill_file, exc)
            return _BASE_SYSTEM_PROMPT
        if not extra:
            return _BASE_SYSTEM_PROMPT
        return f"{_BASE_SYSTEM_PROMPT}\n\n# Modality-specific guidance\n\n{extra}"

    def build_user_prompt(self) -> str:
        block = json.dumps(
            [{"index": i, "params": p} for i, p in self._candidates],
            indent=2,
            default=str,
        )
        return (
            f"Engine: {self._engine_name}\n"
            f"User scenario query: {self._user_query!r}\n"
            f"Chunk size: {len(self._candidates)}\n\n"
            f"Candidates (final parameters):\n{block}\n\n"
            f"Write one paragraph per candidate and call `commit_narratives`."
        )

    def build_tools(self):
        registry = ToolRegistry()
        commit = CommitTool(
            name="commit_narratives",
            description=(
                "Terminal tool: submit one academic-style paragraph per "
                "candidate, keyed by the candidate's index."
            ),
            schema=_COMMIT_SCHEMA,
        )
        registry.register(commit)
        return registry, commit
