"""Spawn tool for subagent creation, adapted from nanobot."""

from __future__ import annotations

from typing import Any, TYPE_CHECKING

from agents.post_processor.agent.tools.base import Tool

if TYPE_CHECKING:
    from agents.post_processor.agent.subagent import SubagentManager


class SpawnTool(Tool):
    name = "spawn"
    description = "Spawn a background subagent to handle a subtask in parallel."

    def __init__(self, subagent_manager: SubagentManager) -> None:
        self._manager = subagent_manager

    @property
    def parameters(self) -> dict[str, Any]:
        return {
            "type": "object",
            "properties": {
                "task": {"type": "string", "description": "Task description for the subagent"},
                "label": {"type": "string", "description": "Short label for tracking (optional)"},
            },
            "required": ["task"],
        }

    async def execute(self, task: str, label: str | None = None, **_: Any) -> str:
        return await self._manager.spawn(task=task, label=label)
