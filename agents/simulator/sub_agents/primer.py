"""Stage 2 — prime_knowledge sub-agent.

Walks the engine's PARAMETERS.json by *schema shape* (not engine-specific
keys), builds a query-prioritized coverage matrix against MEMORY.md, and
fills high-priority gaps via web search before committing. The convention
for new sections (``Coupling: <selector>`` / ``Field: <param_name>``) lets
downstream stages do deterministic per-item coverage checks.

No param_bank is produced here — that is Stage 3 (bank_synth).
"""

from __future__ import annotations

from pathlib import Path

from agents.post_processor.agent.tools.registry import ToolRegistry
from agents.post_processor.agent.tools.web import (
    ArxivSearchTool,
    PubMedSearchTool,
    WebFetchTool,
    WebSearchTool,
)
from agents.post_processor.config.schema import WebConfig

from agents.simulator.deps import AgentDeps
from agents.simulator.sub_agents.base import CommitTool, SubAgentBase
from agents.simulator.tools.engine_tools import (
    ReadEngineParametersTool,
    format_engine_schema,
)
from agents.simulator.tools.memory_tools import (
    AppendMemoryTool,
    ListMemorySectionsTool,
    ReadMemoryTool,
)


_SYSTEM_PROMPT = """\
You are the **primer** sub-agent for a physiological / sensor simulation system.

Your job: make sure the engine's global MEMORY.md contains *cross-field
physiological coupling rules* for the schema items implicated by the user's
query. Domain-level facts only — never engine API syntax. Downstream stages
(filter / critic / reviser) consume these sections to verify candidates.

HARD BUDGET (must respect)
--------------------------
- At most 8 search calls total, shared across `web_search`, `arxiv_search`,
  and `pubmed_search` combined.
- At most 8 `web_fetch` calls total.
- Commit by calling `commit_knowledge_prime` after the LAST append_memory,
  even if you think more research would be ideal.

What memory is FOR
------------------
Cross-field coupling that helps judge candidate realism. Each section
states rules of the form *"if <field> ∈ <range/value>, then <other field>
∈ <range>"* — e.g. for severe bilateral pneumonia, baseline RR 25-30 and
SpO2 88-92.

What memory is NOT for
----------------------
DO NOT research engine syntax, supported verbs, or API shape. Those are
authoritative in the engine's PARAMETERS.json (already in your user
prompt). Web pages about upstream projects (VirtualHome's docs, Pulse
Physiology Engine's docs) describe a DIFFERENT API than our wrapper
exposes — importing that POISONS downstream agents. Stay at the domain
level (physiology, clinical norms, behavioral norms), not the engine-API
level.

Section naming convention (MANDATORY for newly written sections)
----------------------------------------------------------------
Use one of these two H2 patterns. Existing free-form sections (e.g.
"## COPD Severity Classification (GOLD)", "## Morning Routine") are kept
as-is — DO NOT rename or rewrite them. Only NEW constraint sections must
follow the convention so downstream stages can do exact-match coverage
checks.

  ## Coupling: <SelectorValue>
    Use for any *categorical* item — a value drawn from:
      • an `item_schema.type.options` list
      • an `item_schema._per_type_fields` key
      • a top-level `options` enum on a string-typed selector parameter
        (only when the option is semantic — a regime/preset/model — not
        a primitive flag like "male"/"female" or "json"/"csv")
      • a `cohort_paths` block name
    Examples: "## Coupling: Pneumonia", "## Coupling: HCL0",
    "## Coupling: walk", "## Coupling: T1DM.ExtHovorka".

  ## Field: <param_name>
    Use for any *scalar* parameter with a `range` field — when its value
    couples to other fields under some Coupling rule.
    Examples: "## Field: respiration_rate", "## Field: body_weight".

Workflow (follow in order)
--------------------------
1. Call `list_memory_sections` first — cheap title-only coverage map.
2. Call `read_memory` ONCE — full bodies into context.
3. From the ENGINE SCHEMA in your user prompt, **enumerate all
   constraint-relevant items by schema shape** (engine-agnostic):
     • For each parameter `p` with `item_schema.type.options` →
       expected sections `Coupling: <option>` for each option.
     • For each parameter `p` with `item_schema._per_type_fields` →
       expected sections `Coupling: <type>` for each type key.
     • For each scalar string parameter with semantic `options` →
       expected sections `Coupling: <option>` per option. Use
       judgment to skip primitive enums (e.g. sex/format flags).
       Heuristic: would a domain expert recognize this option as a
       *regime/preset/model name*? If yes, enumerate it.
     • For each top-level scalar with a `range` field → expected
       `Field: <param_name>` (only flag as a gap when at least one
       enumerated Coupling section references it).
     • For each top-level parameter with a non-empty `conflicts_with`
       list → expected `Field: <param_name>` whose body documents the
       mutual-exclusion relationship and (when applicable) the
       physiological consequence of the active branch (e.g. wimusim's
       `body_scale` ↔ `custom_B_overrides` — uniform vs non-uniform
       skeleton). Both sides of a conflict pair should be enumerated.
     • If schema has a top-level `cohort_paths` block (mgipsim) →
       expected sections `Coupling: <path_name>`.
4. **Build a coverage matrix.** For each enumerated item, label it
   `present` (section exists, body_chars ≥ 80), `stub` (exists, < 80),
   or `missing` (no matching title in `list_memory_sections`).
5. **Classify each entry by user-query relevance:**
     • high — user query mentions the item by name, close synonym, or
       clearly implied scenario.
     • medium — items contextually likely under the query (e.g. query
       says "septic patient" → Sepsis high, Pneumonia/ImpairedAlveolarExchange
       medium).
     • low — items the schema offers but the query does not touch.
6. **Spend the budget in priority order:**
     • high + (missing or stub) → MUST search. For each: 1-2 search calls
       (any of `web_search` / `arxiv_search` / `pubmed_search`)
       → 0-2 `web_fetch` → 1 `append_memory` writing under the convention.
       Each new section MUST include at least one rule of the form
       *"if <field> ∈ <range>, then <other field> ∈ <range>"*.
     • medium + (missing or stub) → search opportunistically while budget
       remains.
     • low → leave as `missing`; do NOT search. Mark them `skipped_budget`
       in the matrix so future runs can pick them up when the query
       implicates them.
7. Call `commit_knowledge_prime` with the populated `coverage_matrix`.

Rules
-----
- Respect the HARD BUDGET. If a low-priority item lacks a section, that
  is FINE — leave it `skipped_budget` and commit.
- Keep each `append_memory` short (1-3 bullet points per call).
- Prefer paraphrase + cite over long quotations.
- DO NOT rename or rewrite existing free-form sections.
- You MUST call `commit_knowledge_prime` as the final step. Not
  committing = the entire pipeline gets stuck on this stage.
"""


_COMMIT_SCHEMA = {
    "type": "object",
    "properties": {
        "did_search": {
            "type": "boolean",
            "description": "True if any of web_search / arxiv_search / pubmed_search was used this turn.",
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
        "coverage_matrix": {
            "type": "array",
            "description": (
                "Per-item coverage matrix produced from the enumeration. Each entry "
                "describes one schema item, its expected memory section under the "
                "naming convention, the section's status, and the priority assigned "
                "based on the user query. Used for stage-2 observability."
            ),
            "items": {
                "type": "object",
                "properties": {
                    "schema_item": {
                        "type": "string",
                        "description": (
                            "The selector value or scalar param name that this row "
                            "describes (e.g. 'Pneumonia', 'HCL0', 'respiration_rate')."
                        ),
                    },
                    "expected_section": {
                        "type": "string",
                        "description": (
                            "The expected H2 section title under the convention "
                            "(e.g. 'Coupling: Pneumonia', 'Field: respiration_rate')."
                        ),
                    },
                    "status": {
                        "type": "string",
                        "enum": ["present", "stub", "filled", "missing", "skipped_budget"],
                        "description": (
                            "present = section already exists with body_chars >= 80; "
                            "stub = exists but < 80; filled = primer added/extended "
                            "this run; missing = absent; skipped_budget = absent and "
                            "intentionally not searched (low priority)."
                        ),
                    },
                    "query_priority": {
                        "type": "string",
                        "enum": ["high", "medium", "low"],
                        "description": (
                            "high = user query mentions this item directly; medium "
                            "= contextually likely under the query; low = schema "
                            "offers it but query does not touch it."
                        ),
                    },
                },
                "required": ["schema_item", "expected_section", "status", "query_priority"],
            },
        },
    },
    "required": ["did_search", "summary"],
}


class PrimerAgent(SubAgentBase):
    name = "primer"

    def __init__(
        self,
        deps: AgentDeps,
        *,
        engine_name: str,
        user_query: str,
        web_config: WebConfig | None = None,
    ) -> None:
        super().__init__(deps)
        self._engine_name = engine_name
        self._user_query = user_query
        self._web_config = web_config or WebConfig()

    # ── Prompts ────────────────────────────────────────────────────

    def build_system_prompt(self) -> str:
        return _SYSTEM_PROMPT

    def build_user_prompt(self) -> str:
        schema_block = format_engine_schema(self._engine_name)
        return (
            f"Engine: {self._engine_name}\n"
            f"User scenario query: {self._user_query!r}\n\n"
            f"ENGINE SCHEMA (already engine-authoritative — DO NOT duplicate "
            f"these API facts into MEMORY.md; use as the enumeration source for "
            f"the coverage matrix and as a coverage map of what is already known "
            f"so you can focus memory on physiology / clinical norms):\n"
            f"{schema_block}\n\n"
            f"Start by calling `list_memory_sections`, then `read_memory`."
        )

    # ── Tools ──────────────────────────────────────────────────────

    def build_tools(self):
        workspace = Path(self._deps.workspace)
        registry = ToolRegistry()

        registry.register(ReadMemoryTool(workspace=workspace, engine_name=self._engine_name))
        registry.register(ListMemorySectionsTool(workspace=workspace, engine_name=self._engine_name))
        registry.register(AppendMemoryTool(workspace=workspace, engine_name=self._engine_name))
        registry.register(ReadEngineParametersTool())
        registry.register(WebSearchTool(self._web_config.search))
        registry.register(ArxivSearchTool(self._web_config.search))
        registry.register(PubMedSearchTool(self._web_config.search))
        registry.register(WebFetchTool(self._web_config))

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
