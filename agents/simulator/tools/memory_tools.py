"""LLM-callable tools for reading / writing per-engine global memory.

``read_memory(engine_name)`` is given to primer, bank_synth, filter,
critic, reviser, narrator.

``append_memory(section, content, citation?)`` is given ONLY to the primer
(Stage 2) — bank_synth and later stages read but never mutate memory.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from agents.post_processor.agent.tools.base import Tool

from agents.simulator.memory.global_memory import GlobalMemory


class ReadMemoryTool(Tool):
    """Return the full MEMORY.md for an engine (or empty if none yet)."""

    name = "read_memory"
    description = (
        "Read the global domain-knowledge memory for the engine being used. "
        "Returns the full MEMORY.md content as markdown text. "
        "Empty output means no prior knowledge has been stored for this engine."
    )

    def __init__(self, workspace: Path, engine_name: str) -> None:
        self._memory = GlobalMemory(workspace=workspace, engine_name=engine_name)
        self._engine_name = engine_name

    @property
    def parameters(self) -> dict[str, Any]:
        # No parameters — engine is fixed at construction.
        return {"type": "object", "properties": {}, "required": []}

    async def execute(self, **_: Any) -> str:
        text = self._memory.read()
        if not text.strip():
            return f"(MEMORY.md for engine '{self._engine_name}' is empty)"
        return text


class AppendMemoryTool(Tool):
    """Append a fact to a named section of MEMORY.md (primer only)."""

    name = "append_memory"
    description = (
        "Append a fact (with optional citation) to a named section of the "
        "engine's MEMORY.md. If the section does not exist, it is created. "
        "Use concise bullet-point content; 1-3 sentences per call."
    )

    def __init__(self, workspace: Path, engine_name: str) -> None:
        self._memory = GlobalMemory(workspace=workspace, engine_name=engine_name)
        self._engine_name = engine_name

    @property
    def parameters(self) -> dict[str, Any]:
        return {
            "type": "object",
            "properties": {
                "section": {
                    "type": "string",
                    "description": (
                        "H2 section title (e.g. 'HbA1c ranges', 'COPD severity', "
                        "'Meal carbohydrate ranges'). A new section is created "
                        "if it does not already exist."
                    ),
                },
                "content": {
                    "type": "string",
                    "description": (
                        "Concise markdown content to append. Prefer bullet-point "
                        "facts over prose. Keep to 1-3 sentences per call."
                    ),
                },
                "citation": {
                    "type": "string",
                    "description": (
                        "Optional citation (journal / url / book). Appears as "
                        "a trailing <cite:...> marker."
                    ),
                },
            },
            "required": ["section", "content"],
        }

    async def execute(
        self, section: str, content: str, citation: str | None = None, **_: Any
    ) -> str:
        self._memory.append(section=section, content=content, citation=citation)
        return f"Appended {len(content)} chars to memory::{self._engine_name}::{section}"
