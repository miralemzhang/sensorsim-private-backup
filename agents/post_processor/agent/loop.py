"""Post-simulation processing agent (multi-agent architecture only).

``PostProcessorAgent`` is the public facade. Its ``process()`` method delegates
to the ``OrchestratorHarness`` — a Python-driven loop around the LLM
Orchestrator that dispatches five sub-agents (Profiler / Diagnostician /
Modifier / Validator / Reporter) through typed Blackboard slots.

The legacy single-agent loop was removed in rev 3 Phase 6. See
``plans/post_processor_multi_agent_refactor_plan.md`` for the design.
"""

from __future__ import annotations

import logging
from contextlib import AsyncExitStack
from pathlib import Path

from agents.post_processor.agent.context import ContextBuilder
from agents.post_processor.agent.deps import AgentDeps, PostProcessorSettings
from agents.post_processor.agent.memory import MemoryConsolidator
from agents.post_processor.agent.orchestrator_harness import (
    OrchestratorHarness,
    ProcessingResult,
)
from agents.post_processor.agent.runs_cleanup import RunsCleanup
from agents.post_processor.agent.sub_agents._skill_loader import preload_all_skills
from agents.post_processor.agent.tools.mcp import connect_mcp_servers
from agents.post_processor.agent.tools.registry import ToolRegistry
from agents.post_processor.config.schema import Config
from agents.post_processor.providers.base import LLMProvider
from agents.post_processor.providers.registry import create_provider
from agents.post_processor.session.manager import SessionManager

logger = logging.getLogger(__name__)


__all__ = ["PostProcessorAgent", "ProcessingResult"]


class PostProcessorAgent:
    """Public facade — always dispatches to the multi-agent OrchestratorHarness."""

    def __init__(self, config: Config) -> None:
        self.provider: LLMProvider = create_provider(config)
        self.workspace = config.workspace_path
        self.workspace.mkdir(parents=True, exist_ok=True)
        self.model = config.agents.defaults.model
        self.max_iterations = config.agents.defaults.max_tool_iterations or 40
        self.context_window_tokens = config.agents.defaults.context_window_tokens or 65_536
        self.max_tokens = config.agents.defaults.max_tokens or 4096
        self.temperature = config.agents.defaults.temperature
        self._config = config

        # Skills + context (multi-agent path always reads the short AGENTS.md)
        skills_dir = Path(__file__).parent.parent / "skills"
        self.context = ContextBuilder(
            self.workspace, skills_dir, architecture="multi_agent",
        )
        self.session_manager = SessionManager(self.workspace)
        # Unused by the multi-agent path (harness builds its own per-dispatch
        # registries) but MemoryConsolidator still wants a ``ToolRegistry``
        # callable for token budgeting.
        self.tools = ToolRegistry()

        self.memory_consolidator = MemoryConsolidator(
            workspace=self.workspace,
            provider=self.provider,
            model=self.model,
            sessions=self.session_manager,
            context_window_tokens=self.context_window_tokens,
            build_messages=self.context.build_messages,
            get_tool_definitions=self.tools.get_definitions,
        )

        # MCP state
        self._mcp_servers = config.tools.mcp_servers or {}
        self._mcp_connected = False
        self._mcp_stack: AsyncExitStack | None = None

        # Lazily constructed OrchestratorHarness.
        self._harness: OrchestratorHarness | None = None
        self._deps: AgentDeps | None = None

    async def _connect_mcp(self) -> None:
        if self._mcp_connected or not self._mcp_servers:
            return
        self._mcp_stack = AsyncExitStack()
        await self._mcp_stack.__aenter__()
        await connect_mcp_servers(self._mcp_servers, self.tools, self._mcp_stack)
        self._mcp_connected = True

    def _build_harness(self) -> OrchestratorHarness:
        if self._harness is not None:
            return self._harness
        pp_block = dict(self._config.agents.post_processor or {})
        settings = PostProcessorSettings.from_agents_block(
            pp_block,
            fallback_model=self._config.agents.defaults.model,
            fallback_temperature=self._config.agents.defaults.temperature,
            fallback_max_tokens=self._config.agents.defaults.max_tokens,
        )
        # Inject 1-hour cache TTL setting into the provider (LiteLLMProvider
        # honors `_cache_long_ttl` inside `_apply_cache_control`).
        if hasattr(self.provider, "_cache_long_ttl"):
            self.provider._cache_long_ttl = settings.cache_long_ttl
        deps = AgentDeps(
            provider=self.provider,
            workspace=self.workspace,
            memory_store=self.context.memory,
            settings=settings,
            skills_cache=preload_all_skills(),
        )
        self._deps = deps
        self._harness = OrchestratorHarness(
            deps=deps,
            session_manager=self.session_manager,
            memory_consolidator=self.memory_consolidator,
            runs_cleanup=RunsCleanup(self.workspace, keep=settings.runs_retention),
            tools_config=self._config.tools,
        )
        return self._harness

    async def process(
        self,
        simulation_path: str,
        narrative: str | None = None,
        parameters: dict | None = None,
        session_key: str = "default",
        output_path: str | None = None,
    ) -> ProcessingResult:
        """Process a simulation file through the multi-agent pipeline."""
        await self._connect_mcp()
        harness = self._build_harness()
        return await harness.run(
            simulation_path=simulation_path,
            narrative=narrative,
            parameters=parameters,
            session_key=session_key,
            output_path=output_path,
        )

    async def close(self) -> None:
        """Clean up resources."""
        if self._mcp_stack:
            await self._mcp_stack.aclose()
