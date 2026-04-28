"""Stage 7 — critic sub-agent (single-candidate).

Reviews ONE candidate against memory + query and returns a verdict:

* ``PASS``   — parameters are realistic and coherent; advance to narrator + execute.
* ``REVISE`` — flagged issues; reviser should address ``suggestions``.
* ``FAIL``   — unrecoverable domain violation; drop this candidate.

Called inside a ``critic ⇄ reviser`` loop in :mod:`pipeline.finalize`;
the loop exits on PASS or after ``batch.max_revisions`` rounds.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from agents.post_processor.agent.tools.registry import ToolRegistry

from agents.simulator.deps import AgentDeps
from agents.simulator.sub_agents.base import CommitTool, SubAgentBase
from agents.simulator.tools.engine_tools import format_engine_schema
from agents.simulator.tools.memory_tools import ReadMemoryTool


_SYSTEM_PROMPT = """\
You are the **critic** sub-agent for a physiological / sensor simulation system.

Your job: adversarially review ONE candidate parameter set against the
engine's domain memory and the user's scenario. Decide if it is
simulation-ready, needs revision, or should be dropped.

Workflow
--------
1. Read the ENGINE SCHEMA block in the user prompt — it is always inline
   and AUTHORITATIVE for verbs / options / ranges / item_schema. Never
   suggest values outside its ``agent_hint`` / ``options`` lists.
2. Call `read_memory` ONCE (memory may be empty — that's OK).
3. Judge the candidate. Produce a verdict and, if REVISE, concrete
   suggestions the reviser can act on (e.g. "heart_rate_bpm 105 is high
   for a resting baseline in this narrative — lower to 65-75").
4. Call `commit_critique`.

Rules
-----
- **Engine schema (``read_engine_parameters``) is AUTHORITATIVE.** If
  global memory disagrees with the schema (e.g. memory mentions verbs,
  syntax, or options that the schema does NOT list), the schema wins.
  Memory is supplementary context — the engine is the ground truth about
  what it will accept. NEVER suggest adding a prefix, verb, or field
  that is not in the engine schema's ``agent_hint`` / ``options``.
- PASS liberally for creative-but-plausible scenarios; the point is NOT
  to make every candidate the medical average.
- REVISE for specific, fixable issues that the reviser can address by
  CHANGING parameter values. Always enumerate them.
- FAIL for unrecoverable inputs: engine-unsupported verbs / condition
  types / action types, missing required object properties that cannot
  be added via this engine's schema, or internal contradictions that
  cannot be resolved by tweaking values. Prefer FAIL over REVISE when
  the fix would require the reviser to invent new facts outside the
  engine schema.
- On revision rounds ≥ 1: if the candidate has been improved but still
  has minor imperfections, lean toward PASS. Do NOT surface new issues
  each round — that produces unbounded critic ⇄ reviser ping-pong. Only
  flag remaining issues that were *already implied* by the original
  input, not new concerns you just noticed.
- Keep `reason` concise (1-3 sentences).
- Finish by calling `commit_critique`.
"""


_COMMIT_SCHEMA = {
    "type": "object",
    "properties": {
        "verdict": {"type": "string", "enum": ["PASS", "REVISE", "FAIL"]},
        "reason": {
            "type": "string",
            "description": "One- to three-sentence rationale.",
        },
        "suggestions": {
            "type": "array",
            "items": {"type": "string"},
            "description": (
                "Concrete fixable items for the reviser (only when verdict=REVISE)."
            ),
        },
    },
    "required": ["verdict", "reason"],
}


class CriticAgent(SubAgentBase):
    name = "critic"

    def __init__(
        self,
        deps: AgentDeps,
        *,
        engine_name: str,
        user_query: str,
        candidate_params: dict[str, Any],
        revision_round: int,
    ) -> None:
        super().__init__(deps)
        self._engine_name = engine_name
        self._user_query = user_query
        self._params = candidate_params
        self._round = revision_round

    # ── Prompts ────────────────────────────────────────────────────

    def build_system_prompt(self) -> str:
        return _SYSTEM_PROMPT

    def build_user_prompt(self) -> str:
        schema_block = format_engine_schema(self._engine_name)
        return (
            f"Engine: {self._engine_name}\n"
            f"User scenario query: {self._user_query!r}\n"
            f"Revision round: {self._round}\n\n"
            f"ENGINE SCHEMA (authoritative — verdicts must respect these constraints):\n"
            f"{schema_block}\n\n"
            f"Candidate parameters:\n{json.dumps(self._params, indent=2, default=str)}\n\n"
            f"Start by calling `read_memory`. Then `commit_critique`."
        )

    def build_tools(self):
        workspace = Path(self._deps.workspace)
        registry = ToolRegistry()
        registry.register(ReadMemoryTool(workspace=workspace, engine_name=self._engine_name))

        commit = CommitTool(
            name="commit_critique",
            description="Terminal tool: submit the critic's verdict.",
            schema=_COMMIT_SCHEMA,
        )
        registry.register(commit)
        return registry, commit
