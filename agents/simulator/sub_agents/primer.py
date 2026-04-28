"""Stage 2 — prime_knowledge sub-agent.

Reads the engine's global MEMORY.md, judges whether the stored knowledge
is sufficient for the user's scenario, optionally does web search to fill
gaps, and writes new facts back via ``append_memory``. Finally calls
``commit_knowledge_prime`` to signal completion.

No param_bank is produced here — that is Stage 3 (bank_synth).
"""

from __future__ import annotations

from pathlib import Path

from agents.post_processor.agent.tools.base import Tool
from agents.post_processor.agent.tools.registry import ToolRegistry
from agents.post_processor.agent.tools.web import WebFetchTool, WebSearchTool
from agents.post_processor.config.schema import WebConfig, WebSearchConfig

from agents.simulator.deps import AgentDeps
from agents.simulator.sub_agents.base import CommitTool, SubAgentBase
from agents.simulator.tools.engine_tools import format_engine_schema
from agents.simulator.tools.memory_tools import AppendMemoryTool, ReadMemoryTool


_SYSTEM_PROMPT = """\
You are the **primer** sub-agent for a physiological / sensor simulation system.

Your job: make sure the engine's global MEMORY.md contains enough domain
knowledge for downstream agents to judge whether a candidate parameter set
is realistic. You do *not* produce parameters yourself.

HARD BUDGET (must respect)
--------------------------
- At most 3 `web_search` calls total.
- At most 3 `web_fetch` calls total.
- Commit by calling `commit_knowledge_prime` after the LAST append_memory,
  even if you think more research would be ideal. The downstream agents
  also read MEMORY.md over time — you do NOT need a perfect snapshot now.

Scope — what memory IS for
--------------------------
Domain / real-world facts that help judge candidate realism:
  - physiologically plausible ranges (HR, HbA1c, lung volumes, severity...)
  - typical pathology / scenario norms
  - clinical guideline numbers (e.g. ADA glycemic targets, AHA BP thresholds)

Scope — what memory IS NOT for
------------------------------
DO NOT research engine syntax, supported verbs, or API shape. Those are
authoritative in the engine's PARAMETERS.json (agent_hint / options /
item_schema), which is shown inline as the ENGINE SCHEMA block in your
user prompt. It is included so you can see which facts are *already*
engine-authoritative and DO NOT need to be re-encoded — do NOT append
duplicate API facts to memory. Web pages about the upstream projects
(e.g. VirtualHome's own docs, Pulse Physiology Engine's own docs)
describe a DIFFERENT API than our wrapper exposes — importing that info
into memory POISONS downstream agents. Stay at the domain level
(physiology, clinical norms), not the engine-API level.

Workflow
--------
1. Call `read_memory` ONCE to see what is already stored.
2. Decide: given the user's query, does MEMORY.md cover the relevant
   *domain* facts (not engine syntax)?
3. If coverage is good → call `commit_knowledge_prime` with `did_search=false`.
4. Else:
     a. 1-3 targeted `web_search` calls for DOMAIN facts only.
     b. 0-3 `web_fetch` calls on promising URLs.
     c. 1-5 `append_memory` calls with concise bullet facts (+ citation).
     d. Call `commit_knowledge_prime`.

Rules
-----
- Respect the HARD BUDGET. Going over wastes LLM cost and stalls the pipeline.
- Keep each `append_memory` short (1-3 bullet points per call).
- Prefer paraphrase + cite over long quotations.
- You MUST call `commit_knowledge_prime` as the final step. Not committing
  = the entire pipeline gets stuck on this stage.
"""


_COMMIT_SCHEMA = {
    "type": "object",
    "properties": {
        "did_search": {
            "type": "boolean",
            "description": "True if web_search was used this turn.",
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
            f"these API facts into MEMORY.md; use only as a coverage map of "
            f"what is already known so you can focus memory on physiology / "
            f"clinical norms):\n"
            f"{schema_block}\n\n"
            f"Start by calling `read_memory`."
        )

    # ── Tools ──────────────────────────────────────────────────────

    def build_tools(self):
        workspace = Path(self._deps.workspace)
        registry = ToolRegistry()

        registry.register(ReadMemoryTool(workspace=workspace, engine_name=self._engine_name))
        registry.register(AppendMemoryTool(workspace=workspace, engine_name=self._engine_name))
        registry.register(WebSearchTool(self._web_config.search))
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
