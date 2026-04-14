"""Post-simulation processing agent loop — adapted from nanobot AgentLoop.

Removes bus/channel dependencies; exposes direct `process()` and `interactive()` methods.
Retains subagent spawning, MCP integration, and memory consolidation.
"""

from __future__ import annotations

import asyncio
import copy
import logging
from contextlib import AsyncExitStack
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Awaitable

from agents.post_processor.agent.context import ContextBuilder
from agents.post_processor.agent.memory import MemoryConsolidator
from agents.post_processor.agent.subagent import SubagentManager
from agents.post_processor.agent.tools.registry import ToolRegistry
from agents.post_processor.agent.tools.filesystem import ReadFileTool, WriteFileTool, EditFileTool, ListDirTool
from agents.post_processor.agent.tools.web import WebSearchTool, WebFetchTool
from agents.post_processor.agent.tools.shell import ExecTool
from agents.post_processor.agent.tools.spawn import SpawnTool
from agents.post_processor.agent.tools.mcp import connect_mcp_servers
from agents.post_processor.agent.tools.data_loader import LoadSimulationTool, InspectDataTool
from agents.post_processor.agent.tools.signal_analysis import InspectSignalTool, CompareReferenceTool
from agents.post_processor.agent.tools.signal_modifier import (
    AddSensorNoiseTool, AddSignalDriftTool, AddMotionArtifactTool, ModifySignalDynamicsTool,
)
from agents.post_processor.agent.tools.data_saver import SaveProcessedTool, ExportReportTool
from agents.post_processor.config.schema import Config
from agents.post_processor.providers.base import LLMProvider
from agents.post_processor.providers.registry import create_provider
from agents.post_processor.session.manager import SessionManager
from agents.post_processor.utils.helpers import strip_think_blocks, truncate_middle

logger = logging.getLogger(__name__)

_TOOL_RESULT_MAX_CHARS = 16_000


@dataclass
class ProcessingResult:
    """Result of processing a simulation file."""
    output_path: str | None = None
    modifications: list[dict] = field(default_factory=list)
    realism_report: str = ""
    tools_used: list[str] = field(default_factory=list)


class PostProcessorAgent:
    """Post-simulation processing agent for making simulated data more realistic."""

    def __init__(self, config: Config) -> None:
        self.provider: LLMProvider = create_provider(config)
        self.workspace = config.workspace_path
        self.workspace.mkdir(parents=True, exist_ok=True)
        self.model = config.agents.defaults.model
        self.max_iterations = config.agents.defaults.max_tool_iterations or 40
        self.context_window_tokens = config.agents.defaults.context_window_tokens or 65_536
        self.max_tokens = config.agents.defaults.max_tokens or 4096
        self.temperature = config.agents.defaults.temperature

        # Skills directory
        skills_dir = Path(__file__).parent.parent / "skills"

        # Core components
        self.context = ContextBuilder(self.workspace, skills_dir)
        self.session_manager = SessionManager(self.workspace)
        self.tools = ToolRegistry()
        self.subagent_manager = SubagentManager(
            provider=self.provider,
            workspace=self.workspace,
            model=self.model,
            web_search_config=config.tools.web.search,
            web_config=config.tools.web,
            exec_config=config.tools.exec,
        )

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

        # In-memory data store (shared by all domain tools)
        self._loaded_data: dict[str, Any] = {}

        # Register tools
        self._register_tools(config)

    def _register_tools(self, config: Config) -> None:
        """Register all tools: nanobot core + domain-specific."""
        # Core tools (from nanobot)
        self.tools.register(ReadFileTool(self.workspace))
        self.tools.register(WriteFileTool(self.workspace))
        self.tools.register(EditFileTool(self.workspace))
        self.tools.register(ListDirTool(self.workspace))
        self.tools.register(WebSearchTool(config.tools.web.search))
        self.tools.register(WebFetchTool(config.tools.web))
        self.tools.register(ExecTool(config.tools.exec))
        self.tools.register(SpawnTool(self.subagent_manager))

        # Domain-specific tools (new)
        self.tools.register(LoadSimulationTool(self._loaded_data))
        self.tools.register(InspectDataTool(self._loaded_data))
        self.tools.register(InspectSignalTool(self._loaded_data))
        self.tools.register(CompareReferenceTool(self._loaded_data))
        self.tools.register(AddSensorNoiseTool(self._loaded_data))
        self.tools.register(AddSignalDriftTool(self._loaded_data))
        self.tools.register(AddMotionArtifactTool(self._loaded_data))
        self.tools.register(ModifySignalDynamicsTool(self._loaded_data))
        self.tools.register(SaveProcessedTool(self._loaded_data))
        self.tools.register(ExportReportTool(self._loaded_data))

    async def _connect_mcp(self) -> None:
        """Lazy-connect to configured MCP servers."""
        if self._mcp_connected or not self._mcp_servers:
            return
        self._mcp_stack = AsyncExitStack()
        await self._mcp_stack.__aenter__()
        await connect_mcp_servers(self._mcp_servers, self.tools, self._mcp_stack)
        self._mcp_connected = True

    async def process(
        self,
        simulation_path: str,
        narrative: str | None = None,
        parameters: dict | None = None,
        session_key: str = "default",
        output_path: str | None = None,
    ) -> ProcessingResult:
        """Main entry point: process a simulation output file.

        Args:
            simulation_path: Path to .npz or .json simulation output
            narrative: Human-readable description of the simulation scenario
            parameters: Simulation parameter dict (patient config, conditions, etc.)
            session_key: Session key for conversation persistence
            output_path: Optional explicit path where the processed result should be saved

        Returns:
            ProcessingResult with modified data path, modification log, realism report
        """
        # Reset data store for new processing run
        self._loaded_data.clear()

        # Pre-set the output destination so the save tool can pick it up
        if output_path:
            self._loaded_data["output_path"] = output_path

        # Lazy-connect MCP
        await self._connect_mcp()

        # Build user message
        user_message = self._build_input_message(simulation_path, narrative, parameters)

        # Load/create session
        session = self.session_manager.get_or_create(session_key)

        # Maybe consolidate memory
        await self.memory_consolidator.maybe_consolidate_by_tokens(session)

        # Build context
        history = session.get_history()
        messages = self.context.build_messages(
            history=history,
            current_message=user_message,
        )

        # Run agent loop
        turn_offset = 1 + len(history)  # skip system prompt + prior history
        final_content, tools_used, all_messages = await self._run_agent_loop(messages)

        # Auto-save if agent modified data but never called save_processed
        mod_log = self._loaded_data.get("modification_log", [])
        saved = self._loaded_data.get("last_saved_path")
        if mod_log and not saved:
            logger.info("Auto-saving: %d modifications were not saved by agent", len(mod_log))
            save_tool = self.tools.get("save_processed")
            if save_tool:
                fallback_path = output_path or str(
                    Path(simulation_path).parent
                    / (Path(simulation_path).stem + "_processed.json")
                )
                await save_tool.execute(
                    output_path=fallback_path, format="json", include_original=True,
                )

        # Save full turn trace: user msg → tool calls → tool results → final response
        self._save_turn(session, all_messages, turn_offset, final_content)
        self.session_manager.save(session)

        # Consolidate into MEMORY.md + HISTORY.md so every run is persisted
        await self.memory_consolidator.consolidate_after_process(session)

        return ProcessingResult(
            output_path=self._loaded_data.get("last_saved_path"),
            modifications=self._loaded_data.get("modification_log", []),
            realism_report=final_content or "",
            tools_used=tools_used,
        )

    async def interactive(self, session_key: str = "interactive") -> None:
        """Interactive CLI mode for iterative data refinement."""
        await self._connect_mcp()

        session = self.session_manager.get_or_create(session_key)
        print("SensorSim Post-Processing Agent (interactive mode)")
        print("Type 'quit' or 'exit' to stop, 'clear' to reset session.\n")

        while True:
            try:
                user_input = input("You: ").strip()
            except (EOFError, KeyboardInterrupt):
                print("\nGoodbye.")
                break

            if not user_input:
                continue
            if user_input.lower() in ("quit", "exit"):
                break
            if user_input.lower() == "clear":
                session.clear()
                self._loaded_data.clear()
                print("[Session cleared]")
                continue

            # Consolidate if needed
            await self.memory_consolidator.maybe_consolidate_by_tokens(session)

            history = session.get_history()
            messages = self.context.build_messages(
                history=history,
                current_message=user_input,
            )

            turn_offset = 1 + len(history)
            final_content, tools_used, all_messages = await self._run_agent_loop(messages)

            # Save full turn trace
            self._save_turn(session, all_messages, turn_offset, final_content)
            self.session_manager.save(session)

            if final_content:
                print(f"\nAgent: {final_content}\n")
            if tools_used:
                print(f"  [Tools used: {', '.join(tools_used)}]\n")

    async def _run_agent_loop(
        self,
        initial_messages: list[dict],
        on_progress: Callable[[str], Awaitable[None]] | None = None,
    ) -> tuple[str | None, list[str], list[dict]]:
        """Main LLM iteration loop.

        Returns:
            (final_content, tools_used, all_messages)
        """
        messages = list(initial_messages)
        tools_used: list[str] = []
        tool_defs = self.tools.get_definitions()

        for iteration in range(self.max_iterations):
            try:
                response = await self.provider.chat_with_retry(
                    messages=messages,
                    tools=tool_defs if tool_defs else None,
                    model=self.model,
                    max_tokens=self.max_tokens,
                    temperature=self.temperature,
                )
            except Exception as exc:
                logger.error("LLM call failed: %s", exc)
                return f"Error: LLM call failed: {exc}", tools_used, messages

            if response.has_tool_calls:
                # Build assistant message with tool calls
                assistant_msg: dict[str, Any] = {"role": "assistant"}
                if response.content:
                    assistant_msg["content"] = response.content
                assistant_msg["tool_calls"] = [tc.to_openai_tool_call() for tc in response.tool_calls]
                messages.append(assistant_msg)

                # Execute tools
                for tc in response.tool_calls:
                    tool_hint = f"{tc.name}({', '.join(f'{k}={v!r}' for k, v in list(tc.arguments.items())[:3])})"
                    if on_progress:
                        await on_progress(f"Running: {tool_hint}")
                    logger.info("Executing tool: %s", tool_hint)

                    result = await self.tools.execute(tc.name, tc.arguments)
                    tools_used.append(tc.name)

                    # Truncate large results for message history
                    truncated = truncate_middle(result, _TOOL_RESULT_MAX_CHARS)
                    messages.append({
                        "role": "tool",
                        "tool_call_id": tc.id,
                        "name": tc.name,
                        "content": truncated,
                    })
            else:
                # No tool calls — final response
                content = response.content or ""
                content = strip_think_blocks(content)
                return content, tools_used, messages

        logger.warning(
            "Agent loop exhausted %d iterations without final response. "
            "%d tool calls made: %s",
            self.max_iterations,
            len(tools_used),
            ", ".join(tools_used[-5:]),
        )
        return "Reached maximum iterations without final response.", tools_used, messages

    @staticmethod
    def _save_turn(
        session: Any,
        all_messages: list[dict],
        offset: int,
        final_content: str | None,
    ) -> None:
        """Save the complete turn trace into the session.

        ``all_messages`` contains [system, ...history, user, assistant+tool_calls,
        tool_result, ...].  We skip the system prompt and prior history (up to
        *offset*) and persist every message from this turn so the full tool-call
        trace is available for later inspection.

        The final assistant response is NOT part of ``all_messages`` (it is
        returned separately by ``_run_agent_loop``), so we append it at the end.
        """
        for msg in all_messages[offset:]:
            role = msg.get("role")
            # Skip empty assistant messages (no content AND no tool_calls)
            if role == "assistant" and not msg.get("content") and not msg.get("tool_calls"):
                continue
            session.add_message(msg)

        # Append the final assistant text response
        session.add_message({"role": "assistant", "content": final_content or ""})

    def _build_input_message(
        self,
        simulation_path: str,
        narrative: str | None = None,
        parameters: dict | None = None,
    ) -> str:
        """Build the user message from simulation input."""
        parts = [f"Process the simulation output file: {simulation_path}"]

        if narrative:
            parts.append(f"\nScenario: {narrative}")

        if parameters:
            import json
            parts.append(f"\nSimulation parameters:\n```json\n{json.dumps(parameters, indent=2, default=str)}\n```")

        # If an explicit output path was set (e.g. by batch mode), tell the agent
        output_path = self._loaded_data.get("output_path")
        save_instruction = "5. Save the processed data with provenance metadata"
        if output_path:
            save_instruction = f"5. Save the processed data to `{output_path}` with provenance metadata"

        parts.append(
            "\nPlease:\n"
            "1. Load and inspect the simulation data\n"
            "2. Assess realism deficiencies by comparing against real-world references\n"
            "3. Apply appropriate modifications (dynamics first, then drift, then noise/artifacts)\n"
            "4. Validate improvements\n"
            + save_instruction
        )

        return "\n".join(parts)

    async def close(self) -> None:
        """Clean up resources."""
        await self.subagent_manager.cancel_all()
        if self._mcp_stack:
            await self._mcp_stack.aclose()
