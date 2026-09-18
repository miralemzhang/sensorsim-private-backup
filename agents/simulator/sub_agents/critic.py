"""Stage 7 — critic sub-agent (single-candidate, single LLM call).

Reviews ONE candidate against the injected domain memory + query and
returns a verdict:

* ``PASS``   — parameters are realistic and coherent; advance to execute.
* ``REVISE`` — flagged issues; reviser should address ``suggestions``.
* ``FAIL``   — unrecoverable domain violation; drop this candidate.

Verification is item-driven: the pipeline (not the LLM) enumerates the
batch's present schema items and injects the matching ``Coupling:`` /
``Field:`` / ``Global:`` sections as a system-prompt block (see
:mod:`agents.simulator.pipeline.memory_block`). The critic therefore has
no memory tools: it reads the block and calls ``commit_critique`` in a
single turn (``force_commit``). Engine schema and memory live in cached
system blocks; only the candidate JSON varies per call.

Called inside a ``critic ⇄ reviser`` loop in :mod:`pipeline.finalize`;
the loop exits on PASS or after ``batch.max_revisions`` rounds.
"""

from __future__ import annotations

import json
from typing import Any

from agents.post_processor.agent.tools.registry import ToolRegistry

from agents.simulator.deps import AgentDeps
from agents.simulator.sub_agents.base import CommitTool, SubAgentBase
from agents.simulator.tools.engine_tools import format_engine_schema


_SYSTEM_PROMPT = """\
You are the **critic** sub-agent for a physiological / sensor simulation system.

Your job: adversarially verify ONE candidate parameter set against the
engine's domain memory + the user's scenario, item by item. Decide if it
is simulation-ready, needs revision, or should be dropped.

Workflow
--------
1. The ENGINE SCHEMA block (below) is AUTHORITATIVE for verbs / options /
   ranges / item_schema. Never suggest values outside its `agent_hint` /
   `options` lists.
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
3. The DOMAIN MEMORY block (below) already contains every memory section
   relevant to this batch, selected by the pipeline. `Global:` sections
   are background knowledge. There are NO memory tools — do not ask for
   more memory; a section listed under "(omitted for space)" exists but
   is unknown to you; any other absent section does not exist.
4. **Rule strength.** Memory bullets are tagged `[HARD]` or `[SOFT]`
   (untagged bullets in curated `Constraint:` sections are HARD; any
   other untagged bullet is SOFT). ONLY a `[HARD]` rule can justify
   REVISE / FAIL. `[SOFT]` rules (preferences, "typical" values, batch
   diversity strategies, "should"/"prefer" advice) are NEVER grounds for
   REVISE or FAIL — a candidate that ignores every SOFT rule still PASSes.
5. **Per-present-item verification loop:** for each present item, look
   up the matching `Coupling: <selector>` section (and any `Field:
   <param_name>` referenced therein). Check whether the candidate's
   other fields satisfy each `[HARD]` numeric / categorical rule the
   section states. Apply a conditional rule ("If the scenario involves
   X ...") ONLY when the user scenario query actually involves X. Use
   only the section content — do NOT invent rules.
6. Produce a verdict and call `commit_critique` — this is your only tool
   and your only turn.

Verdict rules
-------------
- **FAIL** — a `[HARD]` rule is contradicted with no value-tweak fix
  available (e.g. condition is unsupported by schema, or a *required*
  coupled action is absent and cannot be added). Also FAIL for
  engine-unsupported verbs / condition types / action types.
- **REVISE** — a `[HARD]` rule is violated by a numeric value the
  reviser can change. Suggestions list MUST cite the section title
  verbatim.
- **PASS** — no present item violates a `[HARD]` rule of a matched
  section, OR no matching `Coupling:` section exists for a present item
  (memory silence is the primer's gap to fix on a future run, NOT the
  critic's to invent constraints around), OR only `[SOFT]` rules are
  unmet.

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

Other rules
-----------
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

Output size (strict — latency is proportional to what you write)
-----------------------------------------------------------------
- `reason`: ONE sentence, at most 240 characters, starting with the
  `[<section_title>]` prefix when applicable. State the violated rule and
  the offending value; nothing else.
- `suggestions`: at most 3 items, each at most 80 characters, in the form
  `<param> -> <target value or range> (<section_title>)`.
- `violated_sections`: titles only.
- `rule`: REQUIRED for REVISE / FAIL — a verbatim quote (12+ characters,
  copied exactly) of the `[HARD]` memory bullet, `Constraint:` bullet or
  ENGINE SCHEMA line the verdict relies on. A REVISE/FAIL whose quote is
  not found, or quotes a `[SOFT]` bullet, is discarded and counts as PASS.
- The candidate has ALREADY passed the engine's schema validation
  (ranges, options, conflicts, dependencies): never REVISE/FAIL for a
  value being "outside" a Range, "not in" an Options list, or violating
  a Conflicts-with line — such verdicts are discarded automatically.
  Schema-based verdicts are valid only for cross-parameter statements
  written in a parameter's Description / Hint (e.g. "controller X is
  ExtHovorka only"); quote that sentence, not the Options line.
- No restating of the candidate, no explanations of what PASSes.
"""


_COMMIT_SCHEMA = {
    "type": "object",
    "properties": {
        "verdict": {"type": "string", "enum": ["PASS", "REVISE", "FAIL"]},
        "reason": {
            "type": "string",
            "description": (
                "ONE sentence, max 240 characters. When REVISE/FAIL is "
                "triggered by a coupling violation, MUST start with "
                "'[<section_title>] '."
            ),
        },
        "suggestions": {
            "type": "array",
            "items": {"type": "string"},
            "description": (
                "Max 3 items, max 80 chars each: '<param> -> <target> (<section>)'. "
                "Only when verdict=REVISE."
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
        "rule": {
            "type": "string",
            "description": (
                "REQUIRED for REVISE/FAIL: verbatim quote (12+ chars) of the [HARD] "
                "bullet, Constraint: bullet or schema line the verdict relies on."
            ),
        },
    },
    "required": ["verdict", "reason"],
}


def schema_system_block(engine_name: str) -> str:
    return (
        "ENGINE SCHEMA (authoritative — verdicts and revisions must respect "
        "these constraints, and the schema is the enumeration source for "
        "identifying present items in a candidate):\n"
        f"{format_engine_schema(engine_name)}"
    )


def memory_system_block(memory_block: str) -> str:
    body = memory_block.strip() or "(no memory sections selected for this batch)"
    return (
        "DOMAIN MEMORY (sections selected by the pipeline for this batch; "
        "`Field:` = per-parameter rules, `Coupling:` = rules conditioned on "
        "an option / preset / path, `Global:` = background, `Constraint:` = "
        "human-curated HARD constraints). Bullets tagged `[HARD]` are binding; "
        "`[SOFT]` bullets are advisory only:\n\n"
        f"{body}"
    )


class CriticAgent(SubAgentBase):
    name = "critic"
    force_commit = True

    def __init__(
        self,
        deps: AgentDeps,
        *,
        engine_name: str,
        user_query: str,
        candidate_params: dict[str, Any],
        revision_round: int,
        memory_block: str = "",
    ) -> None:
        super().__init__(deps)
        self._engine_name = engine_name
        self._user_query = user_query
        self._params = candidate_params
        self._round = revision_round
        self._memory_block = memory_block

    # ── Prompts ────────────────────────────────────────────────────

    def build_system_prompt(self) -> list[str]:
        return [
            _SYSTEM_PROMPT,
            schema_system_block(self._engine_name),
            memory_system_block(self._memory_block),
        ]

    def build_user_prompt(self) -> str:
        return (
            f"Engine: {self._engine_name}\n"
            f"User scenario query: {self._user_query!r}\n"
            f"Revision round: {self._round}\n\n"
            f"Candidate parameters:\n{json.dumps(self._params, indent=2, default=str)}\n\n"
            f"Verify item by item against the DOMAIN MEMORY block, then call "
            f"`commit_critique`."
        )

    def build_tools(self):
        registry = ToolRegistry()
        commit = CommitTool(
            name="commit_critique",
            description="Terminal tool: submit the critic's verdict.",
            schema=_COMMIT_SCHEMA,
        )
        registry.register(commit)
        return registry, commit
