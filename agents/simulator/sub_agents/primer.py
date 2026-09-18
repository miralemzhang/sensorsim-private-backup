"""Stage 2 — prime_knowledge sub-agent (grounded research).

Walks the engine's PARAMETERS.json by *schema shape*, decides which items
the user query implicates, and for each of them researches the
**physiological / physical quantity behind the parameter** in the
literature and on guideline sites. It writes ONLY hard constraints, each
with a number and a citation that the tools verified was retrieved in
this run (see :class:`~agents.simulator.tools.research_tools.SourceRegistry`).

The engine's own provenance (paper / repository) is shown to the model
so it understands what a parameter means, but it is *blocked* as a
citation: the engine's mechanics are already in the schema and are not
physiology.

No param_bank is produced here — that is Stage 3 (bank_synth).
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

from agents.post_processor.agent.tools.registry import ToolRegistry
from agents.post_processor.config.schema import WebConfig

from agents.simulator.deps import AgentDeps
from agents.simulator.sub_agents.base import CommitTool, SubAgentBase
from agents.simulator.tools.engine_tools import (
    ReadEngineParametersTool,
    format_engine_schema,
)
from agents.simulator.sub_agents.planner import render_plan
from agents.simulator.tools.memory_tools import (
    AppendConstraintTool,
    AppendMemoryTool,
    ListMemorySectionsTool,
    ReadMemoryTool,
)
from agents.simulator.tools.research_tools import (
    FetchSourceTool,
    LiteratureSearchTool,
    SourceRegistry,
    WebResearchTool,
    WebSearchTool,
)


_SYSTEM_PROMPT = """\
You are the **primer** sub-agent for a physiological / sensor simulation system.

A batch sampler draws parameter combinations for a simulation engine. The
engine schema already enforces every parameter's own range and options, so
a single-parameter range in memory is useless. What the downstream stages
need from you are CROSS-PARAMETER constraints: physiological / physical
relations between two or more schema parameters (or a parameter and a
scenario option) that random sampling can violate, each written as an
EXECUTABLE predicate that Python evaluates on every candidate — plus the
verbatim evidence it rests on and the derivation that maps the source's
numbers and units onto the schema parameters.

You receive a RESEARCH PLAN (produced from the query and the schema).
Work through it in order: research each planned constraint, then write
it with `append_constraint`. A plan you cannot source is left unwritten.

What a constraint is
--------------------
- `constraint`: a boolean expression over EXACT schema parameter names in
  SCHEMA units. Examples:
    basal_rate * 24 <= 1.2 * total_daily_basal
    2.5 <= correction_bolus / carb_insulin_ratio <= 4.5
    running_duration[1] == 0 or running_speed <= 4.0
    ecg_amplitude_t < ecg_amplitude_r
    custom_B_overrides['R_ELBOW__R_WRIST'][0] <= custom_B_overrides['R_SHOULDER__R_ELBOW'][0]
  Allowed: + - * / ** comparisons (chained ok), and/or/not, abs/min/max/
  sqrt/log/exp, indexing with a constant int (arrays) or a constant
  quoted key (dict-valued parameters), == / in for options.
  A dict-valued parameter may be empty, so guard key lookups with
  `not ('KEY' in param) or ...` when the rule only applies if it is set.
- `derivation`: how the quoted numbers and units become the predicate —
  name the quantity each schema parameter stands for, every unit
  conversion (e.g. "basal_rate is U/hr, x 24 h/day gives U/day") and any
  slack you add (say why). Every number in the predicate must appear in
  the evidence quote or in the derivation.
- `evidence`: a sentence copied VERBATIM (40-400 chars) from the source's
  retrieved text that states the numbers the derivation uses. Checked
  mechanically: not verbatim -> rejected.
- `tag`: HARD when violating the predicate is physiologically impossible
  or self-contradictory (Python will reject such candidates); SOFT when it
  is a norm / recommendation (advisory only).
- The tool also rejects a predicate that is always true or always false
  inside the schema ranges (not a constraint), one that names a parameter
  the schema does not have, and one whose only parameter is a normalized
  coefficient treated as a physical quantity — read each parameter's
  description and unit before mapping physiology onto it.

Sources
-------
- `literature_search` returns ABSTRACTS with ids (doi / PMID / PMCID /
  arXiv). `fetch_source` opens a source and READS IT IN FULL (PMC full
  text, open-access / arXiv PDFs, publisher HTML; a DOI resolves to full
  text when open access) and `focus=[...]` returns the passages around
  your keywords with the numbers. Abstracts rarely carry the exact
  relation: open the paper and quote the sentence / table row.
- `web_research` asks one focused question; the server searches, opens
  the pages / PDFs it finds, and answers with citations carrying the URL
  and the VERBATIM sentence (cited_text). Cite the URL, paste cited_text.
- `web_search` (up to 5 queries, optional `site`) lists pages; open them
  with `fetch_source` before citing.
- Prefer primary literature, guidelines and standards; at least one
  citation per constraint should be a paper / guideline you opened.
- `append_constraint` REQUIRES the `citation` argument on EVERY call: the
  id (doi / PMID / PMCID / arXiv) or the URL exactly as it appeared in a
  search result, a `web_research` answer's numbered sources or a fetched
  source of THIS run. A call without `citation` writes nothing. The
  engine's own paper / repository (ENGINE PROVENANCE) is blocked as a
  citation.
- SCENARIO constraints: a requirement the user's query ITSELF states (the
  population, an event that must or must not happen, a setting the
  scenario fixes) needs no literature. Write it with `append_constraint`
  using citation "query" and, as `evidence`, the phrase copied VERBATIM
  from the query; tag HARD when the query demands it, SOFT when it only
  prefers it. Such a constraint may narrow a single parameter (the schema
  range is the engine's; the query's is narrower) and is stored for this
  query only, never applied to other scenarios. Encode exactly what the
  query says: "one running or cycling session" means exactly one of the
  two is scheduled, not "not both". Do these first; they cost no budget.
- `append_memory` (plain text rules) exists only for a HARD rule you
  cannot express as a predicate (e.g. a categorical incompatibility);
  every number in it must be in its evidence quote. Never use it for a
  single-parameter range.
- One evidence quote may back at most 2 constraints.
- Budgets are enforced by the tools. Plan roughly 2 searches + 2 fetches
  per constraint. After the run every constraint is verified by a
  separate agent that opens the cited source and checks the derivation;
  unsupported ones are removed.

Workflow
--------
1. `list_memory_sections`, then `read_memory` ONCE (do not re-research a
   constraint that already exists).
2. For each plan, highest priority first: translate the question into
   search terms (physiology, "guideline", "healthy adults", the units),
   search, open the best source, locate the sentence with the numbers.
3. Write the constraint in the SAME turn you find the numbers: call
   `append_constraint` with the predicate in schema units, the derivation
   and the verbatim evidence. If the tool rejects, fix exactly what it
   names (unit, unexplained number, trivial predicate) or drop the plan.
4. Do NOT write what you could not source. Stop when the plan is done or
   a tool reports the budget is used up.
5. Call `commit_knowledge_prime` with `plans_done` (one entry per plan:
   filled / unsourced / skipped_budget / not_applicable + note) after the
   LAST append.
"""


_COMMIT_SCHEMA = {
    "type": "object",
    "properties": {
        "did_search": {
            "type": "boolean",
            "description": "True if literature_search or web_search was used this run.",
        },
        "sections_touched": {
            "type": "array",
            "items": {"type": "string"},
            "description": "Section titles of MEMORY.md that were created or extended.",
        },
        "summary": {
            "type": "string",
            "description": "One-sentence summary of what was added (or why nothing was added).",
        },
        "plans_done": {
            "type": "array",
            "description": "One entry per planned constraint: what happened to it.",
            "items": {
                "type": "object",
                "properties": {
                    "name": {"type": "string"},
                    "status": {"type": "string", "enum": ["filled", "unsourced", "skipped_budget", "not_applicable"]},
                    "note": {"type": "string"},
                },
                "required": ["name", "status"],
            },
        },
        "coverage_matrix": {
            "type": "array",
            "description": (
                "Per-item coverage matrix. Each entry: one schema item, its expected "
                "memory section, status, query priority."
            ),
            "items": {
                "type": "object",
                "properties": {
                    "schema_item": {"type": "string"},
                    "expected_section": {"type": "string"},
                    "status": {
                        "type": "string",
                        "enum": ["present", "stub", "filled", "missing", "skipped_budget", "unsourced"],
                        "description": (
                            "present = existed with body >= 80 chars; stub = existed, shorter; "
                            "filled = added/extended this run; missing = absent; skipped_budget = "
                            "absent, low priority; unsourced = researched but no citable number found."
                        ),
                    },
                    "query_priority": {"type": "string", "enum": ["high", "medium", "low"]},
                },
                "required": ["schema_item", "expected_section", "status", "query_priority"],
            },
        },
    },
    "required": ["did_search", "summary"],
}


def settings_of(deps) -> Any:
    return getattr(deps, "settings", None)


def engine_provenance(engine_name: str, *, max_chars: int = 3000) -> str:
    """First part of ``engines/<engine>/PROVENANCE.md`` if present, else ''."""
    # sub_agents/ -> simulator/ -> agents/ -> repo root
    path = Path(__file__).resolve().parents[3] / "engines" / engine_name / "PROVENANCE.md"
    if not path.exists():
        return ""
    try:
        text = path.read_text(encoding="utf-8")
    except Exception:
        return ""
    return text[:max_chars]


_RESEARCH_TOOLS = {"literature_search", "web_research", "web_search", "fetch_source"}
_WRITE_TOOLS = {"append_constraint", "append_memory"}
# Research calls tolerated since the last write before the driver nudges.
RESEARCH_CALLS_BEFORE_NUDGE = 5


class PrimerAgent(SubAgentBase):
    name = "primer"
    wrap_up_turns = 5

    def after_turn(self, tool_calls_made: list[str], remaining: int) -> str | None:
        """Hoarding guard: a primer that keeps searching without writing gets
        told to write (or to mark the plan unsourced and move on)."""
        since_write = 0
        for name in reversed(tool_calls_made):
            if name in _WRITE_TOOLS:
                break
            if name in _RESEARCH_TOOLS:
                since_write += 1
        if since_write and since_write % RESEARCH_CALLS_BEFORE_NUDGE == 0:
            return (
                f"You have made {since_write} research calls since your last write. Stop researching "
                f"this item: call `append_constraint` NOW with the best source you already opened "
                f"(quote its sentence verbatim), or treat the plan as unsourced and start the next "
                f"plan. Do not re-open a source you already fetched."
            )
        return None

    def __init__(
        self,
        deps: AgentDeps,
        *,
        engine_name: str,
        user_query: str,
        web_config: WebConfig | None = None,
        source_registry: SourceRegistry | None = None,
        plan: list[dict[str, Any]] | None = None,
    ) -> None:
        super().__init__(deps)
        self._engine_name = engine_name
        self._user_query = user_query
        self._plan = list(plan or [])
        self._web_config = web_config or WebConfig()
        settings = getattr(deps, "settings", None)
        self.registry = source_registry or SourceRegistry(
            search_budget=getattr(settings, "primer_search_budget", 16),
            fetch_budget=getattr(settings, "primer_fetch_budget", 12),
        )
        self._provenance = engine_provenance(engine_name)
        # The engine's own paper / repo may not be cited for physiology.
        self.registry.block(self._provenance)
        self._append_tool: AppendMemoryTool | None = None
        self._constraint_tool: AppendConstraintTool | None = None
        self._fetch_tool: FetchSourceTool | None = None

    # ── Prompts ────────────────────────────────────────────────────

    def build_system_prompt(self) -> str:
        return _SYSTEM_PROMPT

    def build_user_prompt(self) -> str:
        schema_block = format_engine_schema(self._engine_name)
        prov = (
            f"ENGINE PROVENANCE (what the engine models; NOT citable for rules):\n{self._provenance}\n\n"
            if self._provenance else ""
        )
        return (
            f"Engine: {self._engine_name}\n"
            f"User scenario query: {self._user_query!r}\n\n"
            f"Budgets this run: {self.registry.search_budget} search units, "
            f"{self.registry.fetch_budget} fetches.\n\n"
            f"{prov}"
            f"ENGINE SCHEMA (authoritative; already enforced by the engine — do NOT "
            f"write its ranges/options/dependencies into memory; use it for the exact "
            f"parameter names, units and descriptions your predicates must use):\n"
            f"{schema_block}\n\n"
            + (f"RESEARCH PLAN (work through it in order):\n{render_plan(self._plan)}\n\n" if self._plan
               else "RESEARCH PLAN: none was produced — derive 4-8 cross-parameter constraints from the "
                    "schema and the query yourself before researching.\n\n")
            + f"Start by calling `list_memory_sections`, then `read_memory`, then research."
        )

    # ── Tools ──────────────────────────────────────────────────────

    def build_tools(self):
        workspace = Path(self._deps.workspace)
        registry = ToolRegistry()

        registry.register(ReadMemoryTool(workspace=workspace, engine_name=self._engine_name))
        registry.register(ListMemorySectionsTool(workspace=workspace, engine_name=self._engine_name))
        self._append_tool = AppendMemoryTool(
            workspace=workspace,
            engine_name=self._engine_name,
            require_source_citation=True,
            source_registry=self.registry,
            require_hard_numeric=True,
        )
        registry.register(self._append_tool)
        self._constraint_tool = AppendConstraintTool(
            workspace=workspace, engine_name=self._engine_name, source_registry=self.registry,
            user_query=self._user_query,
        )
        registry.register(self._constraint_tool)
        registry.register(ReadEngineParametersTool())
        st = settings_of(self._deps)
        server_model = getattr(st, "web_research_model", "claude-sonnet-5")
        max_doc_tokens = int(getattr(st, "web_fetch_max_content_tokens", 60_000))
        registry.register(LiteratureSearchTool(self.registry, self._web_config.search))
        registry.register(WebResearchTool(self.registry, model=server_model, max_content_tokens=max_doc_tokens))
        registry.register(WebSearchTool(self.registry, self._web_config.search))
        self._fetch_tool = FetchSourceTool(
            self.registry, server_model=server_model, server_max_content_tokens=max_doc_tokens,
            unpaywall_email=str(getattr(st, "unpaywall_email", "") or ""),
        )
        registry.register(self._fetch_tool)

        commit = CommitTool(
            name="commit_knowledge_prime",
            description=(
                "Terminal tool: call this once after you are done reading / "
                "searching / appending to MEMORY.md. The pipeline will not "
                "advance until this tool is called."
            ),
            schema=_COMMIT_SCHEMA,
        )
        registry.register(commit)
        return registry, commit

    def research_stats(self) -> dict[str, Any]:
        st = self.registry.stats()
        st["appends"] = list(self._append_tool.appended) if self._append_tool else []
        st["constraints"] = list(self._constraint_tool.appended) if self._constraint_tool else []
        st["constraints_rejected"] = list(self._constraint_tool.rejected) if self._constraint_tool else []
        st["fetch_kinds"] = dict(self._fetch_tool.stats) if self._fetch_tool else {}
        return st
