"""Simulator agent loop — generates narratives, parameters, and simulated data.

Mirrors the PostProcessorAgent architecture: LLM-driven tool-use loop with
memory consolidation, session persistence, and subagent support.
"""

from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Awaitable

from agents.simulator.agent.context import ContextBuilder
from agents.simulator.agent.tools.engine_schema import ReadEngineParametersTool
from agents.simulator.agent.tools.engine_runner import RunEngineTool
from agents.simulator.agent.tools.param_memory import SaveParamRecordTool, LoadParamHistoryTool
from agents.simulator.agent.tools.narrative_gen import GenerateNarrativeTool
from agents.simulator.agent.tools.param_gen import GenerateParamsTool, ReflectParamsTool

# Reuse infrastructure from post_processor
from agents.post_processor.agent.memory import MemoryConsolidator
from agents.post_processor.agent.subagent import SubagentManager
from agents.post_processor.agent.tools.registry import ToolRegistry
from agents.post_processor.agent.tools.filesystem import ReadFileTool, WriteFileTool, EditFileTool, ListDirTool
from agents.post_processor.agent.tools.web import WebSearchTool, WebFetchTool
from agents.post_processor.agent.tools.shell import ExecTool
from agents.post_processor.agent.tools.spawn import SpawnTool
from agents.post_processor.config.schema import Config
from agents.post_processor.providers.base import LLMProvider
from agents.post_processor.providers.registry import create_provider
from agents.post_processor.session.manager import SessionManager
from agents.post_processor.utils.helpers import strip_think_blocks, truncate_middle

logger = logging.getLogger(__name__)

_TOOL_RESULT_MAX_CHARS = 16_000

# Map modality keywords to engine names
_MODALITY_TO_ENGINE = {
    "cgm": "mgipsim",
    "glucose": "mgipsim",
    "diabetes": "mgipsim",
    "emg": "neuromotion",
    "electromyography": "neuromotion",
    "muscle": "neuromotion",
    "ecg_vitals": "pulse",
    "ecg": "pulse",
    "vitals": "pulse",
    "heart": "pulse",
    "cardiac": "pulse",
    "household_activity": "virtualhome",
    "smart_home": "virtualhome",
    "ambient": "virtualhome",
    "adl": "virtualhome",
}

# Map channel names to engines
_CHANNEL_TO_ENGINE = {
    "ecg_lead3": "pulse",
    "heart_rate": "pulse",
    "systolic_bp": "pulse",
    "diastolic_bp": "pulse",
    "spo2": "pulse",
    "respiration_rate": "pulse",
    "tidal_volume": "pulse",
    "core_temperature": "pulse",
    "blood_glucose": "mgipsim",
    "emg_rms": "neuromotion",
    "emg_center": "neuromotion",
    "emg_center_sd": "neuromotion",
}

# Map modality to skill names
_MODALITY_TO_SKILL = {
    "cgm": "cgm_narrative",
    "emg": "emg_narrative",
    "ecg_vitals": "vitals_narrative",
}


@dataclass
class SimulationOutput:
    """Result of a simulation generation run."""
    output_path: str | None = None
    narrative: str = ""
    subject_profile: dict = field(default_factory=dict)
    params_used: dict = field(default_factory=dict)
    engine_name: str = ""
    reflection_passed: bool = False
    tools_used: list[str] = field(default_factory=list)
    agent_response: str = ""


class SimulatorAgent:
    """Simulation agent — generates narratives, parameters, and runs engines."""

    def __init__(self, config: Config) -> None:
        self.provider: LLMProvider = create_provider(config)
        self.workspace = config.workspace_path
        self.workspace.mkdir(parents=True, exist_ok=True)
        self.model = config.agents.defaults.model
        self.max_iterations = config.agents.defaults.max_tool_iterations or 30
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

        # Shared data store for domain tools
        self._sim_data: dict[str, Any] = {}

        # Register tools
        self._register_tools(config)

    def _register_tools(self, config: Config) -> None:
        """Register all tools: infrastructure (from post_processor) + simulator-specific."""
        # Infrastructure tools
        self.tools.register(ReadFileTool(self.workspace))
        self.tools.register(WriteFileTool(self.workspace))
        self.tools.register(EditFileTool(self.workspace))
        self.tools.register(ListDirTool(self.workspace))
        self.tools.register(WebSearchTool(config.tools.web.search))
        self.tools.register(WebFetchTool(config.tools.web))
        self.tools.register(ExecTool(config.tools.exec))
        self.tools.register(SpawnTool(self.subagent_manager))

        # Simulator-specific tools
        self.tools.register(ReadEngineParametersTool())
        self.tools.register(RunEngineTool(self._sim_data))
        self.tools.register(SaveParamRecordTool(self.workspace, self._sim_data))
        self.tools.register(LoadParamHistoryTool(self.workspace))
        self.tools.register(GenerateNarrativeTool(self._sim_data))
        self.tools.register(GenerateParamsTool(self._sim_data))
        self.tools.register(ReflectParamsTool(self._sim_data))

    def _resolve_engine(self, modality: str, channels: list[str] | None) -> str:
        """Resolve modality + channels to engine name.

        Raises ValueError for unrecognized modality/channel combinations.
        """
        # Try channel-based resolution first
        if channels:
            engines = {_CHANNEL_TO_ENGINE.get(ch) for ch in channels} - {None}
            unknown_channels = [ch for ch in channels if ch not in _CHANNEL_TO_ENGINE]
            if len(engines) == 1:
                return engines.pop()
            if len(engines) > 1:
                raise ValueError(
                    f"Channels map to multiple engines: {engines}. "
                    f"Use a single modality per simulate() call."
                )
            if unknown_channels and not engines:
                raise ValueError(
                    f"Unrecognized channels: {unknown_channels}. "
                    f"Known channels: {list(_CHANNEL_TO_ENGINE.keys())}"
                )

        # Fall back to modality keyword
        modality_lower = modality.lower().replace("-", "_").replace(" ", "_")
        engine = _MODALITY_TO_ENGINE.get(modality_lower)
        if engine is None:
            raise ValueError(
                f"Unknown modality '{modality}'. "
                f"Supported: {list(dict.fromkeys(_MODALITY_TO_ENGINE.values()))}"
            )
        return engine

    async def simulate(
        self,
        modality: str,
        channels: list[str] | None = None,
        user_query: str = "",
        session_key: str = "default",
        output_dir: str | None = None,
        output_format: str = "json",
    ) -> SimulationOutput:
        """Main entry point: generate narrative + params, run engine, save result.

        Args:
            modality: Target modality ('cgm', 'emg', 'ecg_vitals')
            channels: Optional specific channels to simulate
            user_query: Free-form user description of the scenario
            session_key: Session key for conversation persistence
            output_dir: Directory for simulation output
            output_format: 'json' or 'npz'

        Returns:
            SimulationOutput with output path, narrative, params, etc.
        """
        # Reset data store
        self._sim_data.clear()
        if output_dir:
            self._sim_data["output_dir"] = output_dir

        # Resolve engine name
        engine_name = self._resolve_engine(modality, channels)

        # Build user message
        user_message = self._build_input_message(
            modality, engine_name, channels, user_query, output_dir, output_format
        )

        # Determine which skill to load
        skill_names = []
        skill_key = _MODALITY_TO_SKILL.get(modality)
        if skill_key:
            skill_names.append(skill_key)

        # Load/create session
        session = self.session_manager.get_or_create(session_key)

        # Maybe consolidate memory
        await self.memory_consolidator.maybe_consolidate_by_tokens(session)

        # Build context
        history = session.get_history()
        messages = self.context.build_messages(
            history=history,
            current_message=user_message,
            skill_names=skill_names,
        )

        # Run agent loop
        turn_offset = 1 + len(history)
        final_content, tools_used, all_messages = await self._run_agent_loop(messages)

        # Save turn trace
        self._save_turn(session, all_messages, turn_offset, final_content)
        self.session_manager.save(session)

        # Consolidate into MEMORY.md + HISTORY.md
        await self.memory_consolidator.consolidate_after_process(session)

        # Build output
        reflection = self._sim_data.get("reflection", {})
        return SimulationOutput(
            output_path=self._sim_data.get("output_path"),
            narrative=self._sim_data.get("narrative", ""),
            subject_profile=self._sim_data.get("subject_profile", {}),
            params_used=self._sim_data.get("active_params", {}),
            engine_name=self._sim_data.get("active_engine", engine_name),
            reflection_passed=reflection.get("overall_pass", False),
            tools_used=tools_used,
            agent_response=final_content or "",
        )

    async def interactive(self, session_key: str = "interactive") -> None:
        """Interactive CLI mode."""
        session = self.session_manager.get_or_create(session_key)
        print("SensorSim Simulation Agent (interactive mode)")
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
                self._sim_data.clear()
                print("[Session cleared]")
                continue

            await self.memory_consolidator.maybe_consolidate_by_tokens(session)

            history = session.get_history()
            messages = self.context.build_messages(
                history=history,
                current_message=user_input,
            )

            turn_offset = 1 + len(history)
            final_content, tools_used, all_messages = await self._run_agent_loop(messages)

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
        """Main LLM iteration loop. Returns (final_content, tools_used, all_messages)."""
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
                assistant_msg: dict[str, Any] = {"role": "assistant"}
                if response.content:
                    assistant_msg["content"] = response.content
                assistant_msg["tool_calls"] = [tc.to_openai_tool_call() for tc in response.tool_calls]
                messages.append(assistant_msg)

                for tc in response.tool_calls:
                    tool_hint = f"{tc.name}({', '.join(f'{k}={v!r}' for k, v in list(tc.arguments.items())[:3])})"
                    if on_progress:
                        await on_progress(f"Running: {tool_hint}")
                    logger.info("Executing tool: %s", tool_hint)

                    result = await self.tools.execute(tc.name, tc.arguments)
                    tools_used.append(tc.name)

                    truncated = truncate_middle(result, _TOOL_RESULT_MAX_CHARS)
                    messages.append({
                        "role": "tool",
                        "tool_call_id": tc.id,
                        "name": tc.name,
                        "content": truncated,
                    })
            else:
                content = response.content or ""
                content = strip_think_blocks(content)
                return content, tools_used, messages

        logger.warning(
            "Agent loop exhausted %d iterations. Tools used: %s",
            self.max_iterations, ", ".join(tools_used[-5:]),
        )
        return "Reached maximum iterations without final response.", tools_used, messages

    @staticmethod
    def _save_turn(
        session: Any,
        all_messages: list[dict],
        offset: int,
        final_content: str | None,
    ) -> None:
        """Save the complete turn trace into the session."""
        for msg in all_messages[offset:]:
            role = msg.get("role")
            if role == "assistant" and not msg.get("content") and not msg.get("tool_calls"):
                continue
            session.add_message(msg)
        session.add_message({"role": "assistant", "content": final_content or ""})

    def _build_input_message(
        self,
        modality: str,
        engine_name: str,
        channels: list[str] | None,
        user_query: str,
        output_dir: str | None,
        output_format: str,
    ) -> str:
        parts = [
            f"Generate a realistic simulation for the following request:",
            f"",
            f"Modality: {modality}",
            f"Engine: {engine_name}",
        ]

        if channels:
            parts.append(f"Channels: {', '.join(channels)}")

        if user_query:
            parts.append(f"User description: {user_query}")

        parts.append(f"")
        parts.append(f"Output directory: {output_dir or 'simulated_result/'}")
        parts.append(f"Output format: {output_format}")

        parts.append(
            "\nFollow your workflow:\n"
            "1. Load param history (load_param_history) to check for existing scenarios\n"
            "2. Read engine schema (read_engine_parameters) to understand parameters\n"
            "3. Research if needed (web_search) for medical/physiological references\n"
            "4. Generate narrative (generate_narrative) with detailed subject description\n"
            "5. Generate parameters (generate_params) with medical rationale\n"
            "6. Self-reflect (reflect_params) on parameter realism\n"
            "7. Run simulation (run_engine) to produce output data\n"
            "8. Save record (save_param_record) for future deduplication\n"
            "\nAfter completing all steps, provide a brief summary of what was generated."
        )

        return "\n".join(parts)

    async def close(self) -> None:
        """Clean up resources."""
        await self.subagent_manager.cancel_all()
