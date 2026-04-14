"""Subagent manager adapted from nanobot."""

from __future__ import annotations

import asyncio
import logging
import uuid
from typing import Any, TYPE_CHECKING

from agents.post_processor.agent.tools.registry import ToolRegistry
from agents.post_processor.agent.tools.filesystem import ReadFileTool, WriteFileTool, EditFileTool, ListDirTool
from agents.post_processor.agent.tools.shell import ExecTool
from agents.post_processor.agent.tools.web import WebSearchTool, WebFetchTool

if TYPE_CHECKING:
    from pathlib import Path
    from agents.post_processor.providers.base import LLMProvider
    from agents.post_processor.config.schema import WebSearchConfig, ExecToolConfig, WebConfig

logger = logging.getLogger(__name__)

_SUBAGENT_SYSTEM_PROMPT = """You are a subagent for the SensorSim post-simulation processing agent.
You have been spawned to handle a specific subtask. Focus on completing the task efficiently.
You have access to file, shell, and web tools. Report your findings clearly when done."""

_MAX_SUBAGENT_ITERATIONS = 15


class SubagentManager:
    """Manages background subagent execution."""

    def __init__(
        self,
        provider: LLMProvider,
        workspace: Path,
        model: str | None = None,
        web_search_config: Any = None,
        web_config: Any = None,
        exec_config: Any = None,
    ) -> None:
        self._provider = provider
        self._workspace = workspace
        self._model = model or provider.get_default_model()
        self._web_search_config = web_search_config
        self._web_config = web_config
        self._exec_config = exec_config
        self._tasks: dict[str, asyncio.Task] = {}
        self._results: dict[str, str] = {}

    async def spawn(
        self,
        task: str,
        label: str | None = None,
    ) -> str:
        """Spawn a background subagent."""
        task_id = str(uuid.uuid4())[:8]
        display_label = label or task[:50]

        bg_task = asyncio.create_task(
            self._run_subagent(task_id, task, display_label)
        )
        self._tasks[task_id] = bg_task

        return f"Subagent '{display_label}' spawned (id: {task_id}). It will run in the background."

    async def _run_subagent(
        self,
        task_id: str,
        task: str,
        display_label: str,
    ) -> None:
        """Execute subagent with limited tools."""
        tools = ToolRegistry()
        tools.register(ReadFileTool(self._workspace))
        tools.register(WriteFileTool(self._workspace))
        tools.register(EditFileTool(self._workspace))
        tools.register(ListDirTool(self._workspace))
        if self._exec_config:
            tools.register(ExecTool(self._exec_config))
        if self._web_search_config:
            tools.register(WebSearchTool(self._web_search_config))
        if self._web_config:
            tools.register(WebFetchTool(self._web_config))

        messages: list[dict[str, Any]] = [
            {"role": "system", "content": _SUBAGENT_SYSTEM_PROMPT},
            {"role": "user", "content": task},
        ]

        tool_defs = tools.get_definitions()
        final_content = ""

        try:
            for iteration in range(_MAX_SUBAGENT_ITERATIONS):
                response = await self._provider.chat_with_retry(
                    messages=messages,
                    tools=tool_defs if tool_defs else None,
                    model=self._model,
                    max_tokens=4096,
                    temperature=0.3,
                )

                if response.has_tool_calls:
                    # Add assistant message with tool calls
                    assistant_msg: dict[str, Any] = {"role": "assistant"}
                    if response.content:
                        assistant_msg["content"] = response.content
                    assistant_msg["tool_calls"] = [tc.to_openai_tool_call() for tc in response.tool_calls]
                    messages.append(assistant_msg)

                    # Execute tools
                    for tc in response.tool_calls:
                        result = await tools.execute(tc.name, tc.arguments)
                        messages.append({
                            "role": "tool",
                            "tool_call_id": tc.id,
                            "name": tc.name,
                            "content": result,
                        })
                else:
                    final_content = response.content or ""
                    break

            self._results[task_id] = final_content
            logger.info("Subagent '%s' (%s) completed", display_label, task_id)

        except Exception as e:
            self._results[task_id] = f"Subagent error: {e}"
            logger.error("Subagent '%s' (%s) failed: %s", display_label, task_id, e)
        finally:
            self._tasks.pop(task_id, None)

    def get_result(self, task_id: str) -> str | None:
        return self._results.get(task_id)

    def get_running_count(self) -> int:
        return len(self._tasks)

    async def cancel_all(self) -> int:
        count = 0
        for tid, t in list(self._tasks.items()):
            t.cancel()
            count += 1
        self._tasks.clear()
        return count
