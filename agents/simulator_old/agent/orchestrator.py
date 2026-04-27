"""Orchestrator — deterministic state machine that drives the 6 sub-agents.

Phase 4 implementation. Responsibilities:

  1. Resolve the engine deterministically (Python, before any LLM).
  2. Create the Blackboard + run directory.
  3. Dispatch sub-agents sequentially with restricted tool sets and
     per-agent model/temperature/max_iterations.
  4. Drive the Parameterizer ⇄ Critic revise loop.
  5. Enforce the revision budget; abort cleanly on FAIL or budget exhaustion.
  6. Trigger ``RunsCleanup``, record metrics, persist final Blackboard,
     consolidate session memory.
  7. Return a ``SimulationOutput`` with the same public shape as the legacy path.
"""

from __future__ import annotations

import logging
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any, Callable

from agents.post_processor.agent.tools.filesystem import (
    EditFileTool,
    ListDirTool,
    ReadFileTool,
    WriteFileTool,
)
from agents.post_processor.agent.tools.registry import ToolRegistry
from agents.post_processor.agent.tools.web import WebFetchTool, WebSearchTool

from agents.simulator.agent.blackboard import Blackboard
from agents.simulator.agent.engine_resolver import resolve_engine
from agents.simulator.agent.runs_cleanup import RunsCleanup
from agents.simulator.agent.sub_agents.critic import CriticAgent
from agents.simulator.agent.sub_agents.executor import ExecutorAgent
from agents.simulator.agent.sub_agents.narrator import NarratorAgent
from agents.simulator.agent.sub_agents.parameterizer import ParameterizerAgent
from agents.simulator.agent.sub_agents.researcher import ResearcherAgent
from agents.simulator.agent.sub_agents.scout import ScoutAgent
from agents.simulator.agent.subagent_base import SubAgentBase
from agents.simulator.agent.tools.commit_critique import CommitCritiqueTool
from agents.simulator.agent.tools.commit_execution import CommitExecutionTool
from agents.simulator.agent.tools.commit_narrative import CommitNarrativeTool
from agents.simulator.agent.tools.commit_params import CommitParamsTool
from agents.simulator.agent.tools.commit_research_notes import CommitResearchNotesTool
from agents.simulator.agent.tools.commit_scenario_brief import CommitScenarioBriefTool
from agents.simulator.agent.tools.engine_runner import RunEngineTool
from agents.simulator.agent.tools.engine_schema import ReadEngineParametersTool
from agents.simulator.agent.tools.param_memory import (
    LoadParamHistoryTool,
    SaveParamRecordTool,
)

if TYPE_CHECKING:
    from agents.post_processor.agent.memory import MemoryConsolidator
    from agents.post_processor.config.schema import ToolsConfig
    from agents.post_processor.session.manager import Session, SessionManager

    from agents.simulator.agent.deps import AgentDeps

logger = logging.getLogger(__name__)


@dataclass
class SimulationOutput:
    """Public result shape — preserved for backwards compatibility with the
    legacy single-agent path. Multi-agent runs additionally have a Blackboard
    persisted at workspace/runs/{run_id}/blackboard.json.
    """

    output_path: str | None = None
    narrative: str = ""
    subject_profile: dict = field(default_factory=dict)
    params_used: dict = field(default_factory=dict)
    engine_name: str = ""
    reflection_passed: bool = False
    tools_used: list[str] = field(default_factory=list)
    agent_response: str = ""
    # Multi-agent extras (None for legacy path)
    run_id: str | None = None
    abort_reason: str | None = None

    @classmethod
    def from_blackboard(cls, bb: Blackboard) -> "SimulationOutput":
        execution = bb.execution.data
        narrative = bb.narrative.data
        params = bb.params.data
        critique = bb.critique.data

        tools_used: list[str] = []
        for entry in bb.agent_log:
            tool_hint = entry.get("agent")
            if tool_hint:
                tools_used.append(tool_hint)

        return cls(
            output_path=execution.output_path if execution else None,
            narrative=narrative.narrative_text if narrative else "",
            subject_profile=narrative.subject_profile if narrative else {},
            params_used=params.params if params else {},
            engine_name=bb.request.get("engine_name", ""),
            reflection_passed=(critique is not None and critique.verdict == "PASS"),
            tools_used=tools_used,
            agent_response="",
            run_id=bb.run_id,
            abort_reason=None,
        )


class Orchestrator:
    """Sequential dispatcher for the 6-sub-agent multi-agent simulator."""

    def __init__(
        self,
        deps: "AgentDeps",
        session_manager: "SessionManager",
        memory_consolidator: "MemoryConsolidator",
        runs_cleanup: RunsCleanup,
        tools_config: "ToolsConfig",
    ) -> None:
        self._deps = deps
        self._session_manager = session_manager
        self._memory = memory_consolidator
        self._runs_cleanup = runs_cleanup
        self._tools_config = tools_config

        self._factories: dict[str, Callable[[Blackboard, "Session", ToolRegistry], SubAgentBase]] = {
            "scout": lambda bb, s, t: ScoutAgent(deps, bb, s, t),
            "researcher": lambda bb, s, t: ResearcherAgent(deps, bb, s, t),
            "narrator": lambda bb, s, t: NarratorAgent(deps, bb, s, t),
            "parameterizer": lambda bb, s, t: ParameterizerAgent(deps, bb, s, t),
            "critic": lambda bb, s, t: CriticAgent(deps, bb, s, t),
            "executor": lambda bb, s, t: ExecutorAgent(deps, bb, s, t),
        }
        self._slot_of = {
            "scout": "scout",
            "researcher": "research",
            "narrator": "narrative",
            "parameterizer": "params",
            "critic": "critique",
            "executor": "execution",
        }

    # ── Entrypoint ──────────────────────────────────────────────────

    async def run(self, request: dict, session_key: str) -> SimulationOutput:
        # Phase 0: deterministic pre-LLM work.
        self._runs_cleanup.sweep()
        engine_name = resolve_engine(request["modality"], request.get("channels"))
        request = {**request, "engine_name": engine_name}

        session = self._session_manager.get_or_create(session_key)
        await self._memory.maybe_consolidate_by_tokens(session)
        bb = Blackboard.new(
            session_key=session_key,
            workspace=self._deps.workspace,
            request=request,
        )

        start = time.monotonic()
        try:
            # Phase 1 — Scout (always)
            if not await self._safe_dispatch("scout", bb, session):
                return self._abort(bb, "Scout failed")

            # Phase 2 — Researcher (conditional)
            if bb.scout.data is not None and bb.scout.data.needs_research:
                if not await self._safe_dispatch("researcher", bb, session):
                    return self._abort(bb, "Researcher failed")
            else:
                bb.mark_skipped("research", "scout: needs_research=False")

            # Phase 3 — Narrator
            if not await self._safe_dispatch("narrator", bb, session):
                return self._abort(bb, "Narrator failed")

            # Phases 4–5 — Parameterizer ⇄ Critic revise loop
            verdict: str | None = None
            max_revisions = self._deps.settings.max_revisions
            for cycle in range(max_revisions + 1):
                if not await self._safe_dispatch("parameterizer", bb, session):
                    return self._abort(bb, f"Parameterizer failed (cycle {cycle})")
                if not await self._safe_dispatch("critic", bb, session):
                    return self._abort(bb, f"Critic failed (cycle {cycle})")

                critique = bb.critique.data
                verdict = critique.verdict if critique else None
                if verdict in ("PASS", "FAIL"):
                    break

                # verdict == REVISE
                target = critique.revision_target if critique else "none"
                bb.log_revision(
                    target=target,
                    reason=critique.revision_suggestions if critique else "",
                    revision_num=cycle + 1,
                )
                if target in ("narrative", "both"):
                    if not await self._safe_dispatch("narrator", bb, session):
                        return self._abort(
                            bb, f"Narrator-revise failed (cycle {cycle})"
                        )
                # Parameterizer is re-dispatched at the top of the next iteration.

            if verdict != "PASS":
                return self._abort(
                    bb, f"Did not reach PASS (final verdict={verdict})"
                )

            # Phase 6 — Executor (only on PASS)
            if not await self._safe_dispatch("executor", bb, session):
                return self._abort(bb, "Executor failed")

        finally:
            bb.record_metrics(
                wall_clock_s=time.monotonic() - start,
                n_revisions=float(len(bb.revision_log)),
                n_failed_slots=float(
                    sum(
                        1
                        for name in (
                            "scout", "research", "narrative",
                            "params", "critique", "execution",
                        )
                        if getattr(bb, name).status == "failed"
                    )
                ),
            )
            self._session_manager.save(session)
            bb.persist()
            await self._memory.consolidate_after_process(session)

        return SimulationOutput.from_blackboard(bb)

    # ── Internal helpers ────────────────────────────────────────────

    async def _safe_dispatch(
        self, name: str, bb: Blackboard, session: "Session"
    ) -> bool:
        tools = self._build_tool_registry_for(name, bb)
        agent = self._factories[name](bb, session, tools)
        slot_name = self._slot_of[name]
        bb.log_dispatch(agent=name, phase=slot_name, outcome="starting")
        try:
            await agent.run()
        except Exception as exc:
            logger.exception("orchestrator: %s raised", name)
            bb.mark_failed(slot_name, reason=repr(exc), agent=name)
            bb.log_dispatch(agent=name, phase=slot_name, outcome=f"exception: {exc}")
            return False

        slot = getattr(bb, slot_name)
        ok = slot.status == "committed"
        bb.log_dispatch(
            agent=name,
            phase=slot_name,
            outcome=("committed" if ok else f"not-committed ({slot.status})"),
        )
        return ok

    def _build_tool_registry_for(self, agent_name: str, bb: Blackboard) -> ToolRegistry:
        """Build a per-dispatch ToolRegistry containing only allowed tools."""
        # All possible tools, instantiated on demand.
        all_tools: dict[str, Any] = {
            # Filesystem
            "read_file": lambda: ReadFileTool(self._deps.workspace),
            "write_file": lambda: WriteFileTool(self._deps.workspace),
            "edit_file": lambda: EditFileTool(self._deps.workspace),
            "list_dir": lambda: ListDirTool(self._deps.workspace),
            # Web (Researcher / Critic)
            "web_search": lambda: WebSearchTool(self._tools_config.web.search),
            "web_fetch": lambda: WebFetchTool(self._tools_config.web),
            # Engine schema
            "read_engine_parameters": lambda: ReadEngineParametersTool(),
            # Param memory
            "load_param_history": lambda: LoadParamHistoryTool(self._deps.workspace),
            "save_param_record": lambda: SaveParamRecordTool(self._deps.workspace, state=bb),
            # Engine runner (Executor)
            "run_engine": lambda: RunEngineTool(bb),
            # Commit tools (one per agent)
            "commit_scenario_brief": lambda: CommitScenarioBriefTool(bb),
            "commit_research_notes": lambda: CommitResearchNotesTool(bb),
            "commit_narrative": lambda: CommitNarrativeTool(bb),
            "commit_params": lambda: CommitParamsTool(bb),
            "commit_critique": lambda: CommitCritiqueTool(bb),
            "commit_execution": lambda: CommitExecutionTool(bb),
        }

        # Per-agent allowlists (mirrors each sub-agent's allowed_tools).
        allowlist: dict[str, frozenset[str]] = {
            "scout": ScoutAgent.allowed_tools,
            "researcher": ResearcherAgent.allowed_tools,
            "narrator": NarratorAgent.allowed_tools,
            "parameterizer": ParameterizerAgent.allowed_tools,
            "critic": CriticAgent.allowed_tools,
            "executor": ExecutorAgent.allowed_tools,
        }
        allowed = allowlist[agent_name]

        registry = ToolRegistry()
        for tool_name in allowed:
            factory = all_tools.get(tool_name)
            if factory is None:
                logger.warning(
                    "orchestrator: agent %s requested unknown tool %s",
                    agent_name,
                    tool_name,
                )
                continue
            registry.register(factory())

        # Per-agent tool budgets (rev 2 namespacing).
        if agent_name == "researcher":
            bb.seed_budget("researcher", "web_search", 5)
            bb.seed_budget("researcher", "web_fetch", 5)
        elif agent_name == "critic":
            bb.seed_budget("critic", "web_search", 3)
            bb.seed_budget("critic", "read_engine_parameters", 1)

        return registry

    def _abort(self, bb: Blackboard, reason: str) -> SimulationOutput:
        logger.warning("orchestrator: aborting run %s — %s", bb.run_id, reason)
        out = SimulationOutput.from_blackboard(bb)
        out.abort_reason = reason
        out.output_path = None
        out.reflection_passed = False
        return out
