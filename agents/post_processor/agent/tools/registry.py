"""Tool registry adapted from nanobot."""

from __future__ import annotations

import logging
import traceback
from typing import Any

from agents.post_processor.agent.tools.base import Tool

logger = logging.getLogger(__name__)


class ToolRegistry:
    """Dynamic tool management and execution."""

    def __init__(self) -> None:
        self._tools: dict[str, Tool] = {}

    def register(self, tool: Tool) -> None:
        self._tools[tool.name] = tool

    def unregister(self, name: str) -> None:
        self._tools.pop(name, None)

    def get(self, name: str) -> Tool | None:
        return self._tools.get(name)

    def has(self, name: str) -> bool:
        return name in self._tools

    @property
    def tool_names(self) -> list[str]:
        return list(self._tools.keys())

    def get_definitions(self) -> list[dict[str, Any]]:
        """All tool definitions in OpenAI function-calling format."""
        return [t.to_schema() for t in self._tools.values()]

    async def execute(self, name: str, params: dict[str, Any]) -> str:
        """Execute a tool by name with the given params."""
        tool = self._tools.get(name)
        if not tool:
            available = ", ".join(sorted(self._tools.keys()))
            return f"Error: Unknown tool '{name}'. Available: {available}"

        try:
            casted = tool.cast_params(params)
            errors = tool.validate_params(casted)
            if errors:
                return f"Error: Validation failed for '{name}': {'; '.join(errors)}"
            return await tool.execute(**casted)
        except Exception as exc:
            tb = traceback.format_exc()
            logger.error("Tool '%s' failed: %s\n%s", name, exc, tb)
            hint = f"Error executing '{name}': {exc}"
            return hint
