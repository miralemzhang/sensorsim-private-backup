"""LLM-callable tools for reading / writing per-engine global memory.

``read_memory(engine_name)`` is given to primer, bank_synth, filter,
critic, reviser, narrator.

``append_memory(section, content, citation?)`` is given ONLY to the primer
(Stage 2) — bank_synth and later stages read but never mutate memory.

``list_memory_sections()`` is a cheap title-only coverage map exposed to
primer + critic so they can do per-engine constraint coverage checks
without paying the token cost of reading the full file.
"""

from __future__ import annotations

import json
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


class ListMemorySectionsTool(Tool):
    """Return only the H2 section titles in MEMORY.md (title-only coverage map).

    Cheaper than ``read_memory`` — primer / critic call this first to decide
    whether a coupling section already exists for a given schema item before
    deciding to fetch the full file or web-search.
    """

    name = "list_memory_sections"
    description = (
        "List the H2 section titles in the engine's MEMORY.md, with each "
        "section's body length. Cheap coverage map (no body content). Use "
        "BEFORE `read_memory` to decide whether a Coupling/Field section "
        "already covers a given schema item."
    )

    def __init__(self, workspace: Path, engine_name: str) -> None:
        self._memory = GlobalMemory(workspace=workspace, engine_name=engine_name)
        self._engine_name = engine_name

    @property
    def parameters(self) -> dict[str, Any]:
        return {"type": "object", "properties": {}, "required": []}

    async def execute(self, **_: Any) -> str:
        sections = self._memory.sections()
        entries = [
            {
                "title": title,
                "body_chars": len(body),
                "has_citation": "<cite:" in body,
            }
            for title, body in sections.items()
        ]
        return json.dumps(entries, ensure_ascii=False)
