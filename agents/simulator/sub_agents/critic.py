"""Stage 7 — critic sub-agent (single-candidate).

Reviews ONE candidate against memory + query and returns a verdict:

* ``PASS``   — parameters are realistic and coherent; advance to narrator + execute.
* ``REVISE`` — flagged issues; reviser should address ``suggestions``.
* ``FAIL``   — unrecoverable domain violation; drop this candidate.

Verification is item-driven: critic walks the candidate's structured fields
by schema shape, looks up the corresponding ``Coupling: <selector>`` /
``Field: <param>`` sections in MEMORY.md, and verifies coupling rules
explicitly. When a coupling rule is violated, the verdict ``reason`` MUST
start with ``[<section_title>] `` so the violation is machine-checkable.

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
from agents.simulator.tools.memory_tools import (
    ListMemorySectionsTool,
    ReadMemoryTool,
)


_SYSTEM_PROMPT = """\
You are the **critic** sub-agent for a physiological / sensor simulation system.

Your job: adversarially verify ONE candidate parameter set against the
engine's domain memory + the user's scenario, item by item. Decide if it
is simulation-ready, needs revision, or should be dropped.

Workflow
--------
1. Read the ENGINE SCHEMA block in your user prompt — it is AUTHORITATIVE
   for verbs / options / ranges / item_schema. Never suggest values
   outside its `agent_hint` / `options` lists.
2. From the Candidate JSON, **identify present items by schema shape**:
     • For each `array[object]` parameter (e.g. `conditions`,
       `timed_actions`), every entry's `type` field is a present
       categorical item → look for `Coupling: <type>`.
     • For each scalar string parameter with semantic `options` (e.g.
       `controller_name`, `motion_preset`), the candidate's chosen
       value is a present categorical item → look for `Coupling: <value>`.
     • For each scalar with a `range` whose value is set, it is a
       present scalar → look for `Field: <param_name>`.
     • For mgipsim, the active cohort path (preset vs synthesized,
       derivable from whether `patient_names` is null) is a present
       categorical item → look for `Coupling: <path>`.
3. Call `list_memory_sections` to see which Coupling/Field sections
   exist (cheap title-only).
4. Call `read_memory` ONCE for full bodies.
5. **Per-present-item verification loop:** for each present item, look
   up the matching `Coupling: <selector>` section (and any `Field:
   <param_name>` referenced therein). Check whether the candidate's
   other fields satisfy each numeric / categorical rule the section
   states. Use only the section content — do NOT invent rules.
6. Produce a verdict.
7. Call `commit_critique`.

Verdict rules
-------------
- **FAIL** — a coupling rule is contradicted with no value-tweak fix
  available (e.g. condition is unsupported by schema, or a *required*
  coupled action is absent and cannot be added). Also FAIL for
  engine-unsupported verbs / condition types / action types.
- **REVISE** — a coupling rule is violated by a numeric value the
  reviser can change. Suggestions list MUST cite the section title
  verbatim.
- **PASS** — no present item violates a matched section, OR no
  matching `Coupling:` section exists for a present item (memory
  silence is the primer's gap to fix on a future run, NOT the critic's
  to invent constraints around).

Verdict reason format (MANDATORY when REVISE/FAIL is triggered by a
coupling violation)
-----------------------------------------------------------------
The `reason` field MUST start with `"[<section_title>] "` — for example:
  "[Coupling: Pneumonia] candidate respiration_rate=13.4 violates this
  section's stated norm of 25-30 for severity ≥ 0.5."
Also populate `violated_sections` with the section titles that were
violated (one entry per cited section). For non-coupling REVISE/FAIL
(e.g. schema-unsupported verb), the prefix is not required and
`violated_sections` may be omitted.

Other rules (preserved)
-----------------------
- **Engine schema is AUTHORITATIVE.** If memory disagrees with the
  schema (e.g. memory mentions verbs / options that the schema does NOT
  list), the schema wins. NEVER suggest a prefix, verb, or field that is
  not in the schema's `agent_hint` / `options`.
- PASS liberally for creative-but-plausible scenarios; the point is NOT
  to make every candidate the medical average.
- On revision rounds ≥ 1: lean toward PASS for minor remaining issues
  to avoid unbounded critic ⇄ reviser ping-pong. Only re-flag issues
  *already implied* by the original input, not new concerns you just
  noticed.
- Keep `reason` concise (1-3 sentences).
- Finish by calling `commit_critique`.
"""


_COMMIT_SCHEMA = {
    "type": "object",
    "properties": {
        "verdict": {"type": "string", "enum": ["PASS", "REVISE", "FAIL"]},
        "reason": {
            "type": "string",
            "description": (
                "One- to three-sentence rationale. When REVISE/FAIL is "
                "triggered by a coupling violation, MUST start with "
                "'[<section_title>] '."
            ),
        },
        "suggestions": {
            "type": "array",
            "items": {"type": "string"},
            "description": (
                "Concrete fixable items for the reviser (only when verdict=REVISE)."
            ),
        },
        "violated_sections": {
            "type": "array",
            "items": {"type": "string"},
            "description": (
                "Optional. Memory section titles that this verdict cites as "
                "violated (e.g. ['Coupling: Pneumonia']). Used for "
                "machine-checking the verdict and stage-7 observability."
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
            f"ENGINE SCHEMA (authoritative — verdicts must respect these "
            f"constraints, and the schema is your enumeration source for "
            f"identifying present items in the candidate):\n"
            f"{schema_block}\n\n"
            f"Candidate parameters:\n{json.dumps(self._params, indent=2, default=str)}\n\n"
            f"Start by calling `list_memory_sections`, then `read_memory`. "
            f"Then `commit_critique`."
        )

    def build_tools(self):
        workspace = Path(self._deps.workspace)
        registry = ToolRegistry()
        registry.register(ReadMemoryTool(workspace=workspace, engine_name=self._engine_name))
        registry.register(ListMemorySectionsTool(workspace=workspace, engine_name=self._engine_name))

        commit = CommitTool(
            name="commit_critique",
            description="Terminal tool: submit the critic's verdict.",
            schema=_COMMIT_SCHEMA,
        )
        registry.register(commit)
        return registry, commit
