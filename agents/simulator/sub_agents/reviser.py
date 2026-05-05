"""Stage 7 — reviser sub-agent (single-candidate).

Given the critic's suggestions, produces a revised parameter dict. The
revised dict is then re-submitted to the critic. The loop exits on PASS
or after ``batch.max_revisions`` rounds.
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
You are the **reviser** sub-agent for a physiological / sensor simulation system.

Your job: given a candidate parameter set and the critic's specific
suggestions, produce a revised parameter set that addresses the flagged
issues without unnecessarily changing unaffected fields.

Workflow
--------
1. The ENGINE SCHEMA block in the user prompt is always inline and is
   AUTHORITATIVE for ranges / options / item_schema / dependencies. Use
   it to validate every change you make.
2. Call `read_memory` ONCE if you need a sanity check on domain ranges.
   Often you can skip this if the critic's suggestions are concrete.
3. Produce a MINIMAL revised dict. Do NOT wipe and regenerate — only
   change what the critic called out.
4. Call `commit_revised_params` with the full revised dict (all fields,
   not just diffs).

Rules
-----
- **Engine schema (``read_engine_parameters``) is AUTHORITATIVE.** If
  the critic's suggestions disagree with the schema (e.g. suggest verbs
  or syntax the schema does NOT list), treat the schema as ground truth
  and do NOT inject schema-invalid values. Memory is supplementary only.
- The revised dict MUST be a full parameter dict the engine can consume
  (same shape as the input, with the fixes applied).
- **Do not modify fields that the critic did NOT flag.** Your job is a
  precise patch — if a field was fine, leave it alone. Rewriting a
  sampled-but-working script / conditions / timed_actions entry is a
  leading cause of pipeline failure.
- Do not introduce new fields or values the engine doesn't recognize.
  If the engine schema lists supported verbs / condition types / action
  types explicitly, stay within that list.
- Respect engine dependencies — e.g. if you set `use_custom_patient=false`
  in pulse, drop the `age`/`weight_kg`/`conditions` fields that depend on it.
- Finish by calling `commit_revised_params`.
"""


_COMMIT_SCHEMA = {
    "type": "object",
    "properties": {
        "revised_params": {
            "type": "object",
            "description": (
                "Full parameter dict after applying the critic's suggestions. "
                "Keep untouched fields intact."
            ),
        },
        "diff_summary": {
            "type": "string",
            "description": "One-sentence summary of what was changed.",
        },
    },
    "required": ["revised_params"],
}


class ReviserAgent(SubAgentBase):
    name = "reviser"

    def __init__(
        self,
        deps: AgentDeps,
        *,
        engine_name: str,
        user_query: str,
        candidate_params: dict[str, Any],
        critic_reason: str,
        critic_suggestions: list[str],
    ) -> None:
        super().__init__(deps)
        self._engine_name = engine_name
        self._user_query = user_query
        self._params = candidate_params
        self._critic_reason = critic_reason
        self._critic_suggestions = critic_suggestions

    def build_system_prompt(self) -> str:
        return _SYSTEM_PROMPT

    def build_user_prompt(self) -> str:
        suggestions_block = (
            "\n".join(f"- {s}" for s in self._critic_suggestions)
            or "(no specific suggestions; use critic reason as guidance)"
        )
        schema_block = format_engine_schema(self._engine_name)
        return (
            f"Engine: {self._engine_name}\n"
            f"User scenario query: {self._user_query!r}\n\n"
            f"ENGINE SCHEMA (authoritative — every revised value must satisfy these constraints):\n"
            f"{schema_block}\n\n"
            f"Current parameters:\n{json.dumps(self._params, indent=2, default=str)}\n\n"
            f"Critic reason: {self._critic_reason}\n"
            f"Critic suggestions:\n{suggestions_block}\n\n"
            f"Apply the minimal edit and `commit_revised_params`."
        )

    def build_tools(self):
        workspace = Path(self._deps.workspace)
        registry = ToolRegistry()
        registry.register(ReadMemoryTool(workspace=workspace, engine_name=self._engine_name))

        commit = CommitTool(
            name="commit_revised_params",
            description=(
                "Terminal tool: submit the revised full parameter dict. It will "
                "be re-submitted to the critic for another round."
            ),
            schema=_COMMIT_SCHEMA,
        )
        registry.register(commit)
        return registry, commit
