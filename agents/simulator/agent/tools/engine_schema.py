"""Tool for reading engine PARAMETERS.json schemas."""

from __future__ import annotations

import json
import logging
from typing import Any

from agents.post_processor.agent.tools.base import Tool

logger = logging.getLogger(__name__)


class ReadEngineParametersTool(Tool):
    """Read a simulation engine's PARAMETERS.json so the LLM understands available parameters."""

    name = "read_engine_parameters"
    description = (
        "Read the PARAMETERS.json schema for a simulation engine. "
        "Returns all parameters with types, ranges, defaults, priorities, and hints."
    )

    @property
    def parameters(self) -> dict[str, Any]:
        return {
            "type": "object",
            "properties": {
                "engine_name": {
                    "type": "string",
                    "description": "Engine name: 'mgipsim', 'neuromotion', or 'pulse'",
                    "enum": ["mgipsim", "neuromotion", "pulse"],
                },
            },
            "required": ["engine_name"],
        }

    async def execute(self, engine_name: str, **_: Any) -> str:
        try:
            from engines import EngineRegistry

            schema = EngineRegistry.get_parameters_schema(engine_name)
        except Exception as e:
            return f"Error reading parameters for '{engine_name}': {e}"

        lines = [
            f"Engine: {schema.get('engine', engine_name)}",
            f"Version: {schema.get('version', '?')}",
            f"Modality: {schema.get('modality', '?')}",
            f"Description: {schema.get('description', '')}",
            f"Modality details: {schema.get('modality_description', '')}",
            "",
            "PARAMETERS:",
            "",
        ]

        params = schema.get("parameters", {})
        for name, spec in params.items():
            priority = spec.get("priority", "advanced")
            ptype = spec.get("type", "?")
            default = spec.get("default")
            group = spec.get("group", "")

            lines.append(f"  {name} ({ptype}, priority={priority}, group={group}):")
            lines.append(f"    Description: {spec.get('description', '')}")

            if "range" in spec:
                unit = spec.get("unit", "")
                lines.append(f"    Range: {spec['range']} {unit}".rstrip())
            if "options" in spec:
                lines.append(f"    Options: {spec['options']}")
            if default is not None:
                lines.append(f"    Default: {json.dumps(default)}")
            if "agent_hint" in spec:
                lines.append(f"    Hint: {spec['agent_hint']}")
            if "depends_on" in spec:
                lines.append(f"    Active when: {spec['depends_on']}")
            if "semantic_role" in spec:
                lines.append(f"    Semantic role: {spec['semantic_role']}")

            # Show item_schema for array[object] types (conditions, timed_actions)
            if "item_schema" in spec:
                lines.append(f"    Item schema: {json.dumps(spec['item_schema'], indent=6)}")

            lines.append("")

        # Routing hints
        hints = schema.get("routing_hints", {})
        if hints:
            lines.append("ROUTING HINTS:")
            if "keywords" in hints:
                lines.append(f"  Keywords: {', '.join(hints['keywords'])}")
            if "signal_types" in hints:
                lines.append(f"  Signal types: {', '.join(hints['signal_types'])}")
            lines.append("")

        return "\n".join(lines)
