"""Engine-related LLM tools for the simulator sub-agents.

Only :class:`ReadEngineParametersTool` is exposed to LLM sub-agents right
now — it pretty-prints an engine's PARAMETERS.json so the LLM has every
constraint in context when producing the param_bank (Stage 3) or critiquing
candidates (Stage 7).

Actual engine execution is driven by :mod:`pipeline.execute` directly,
without an LLM gate — there is no equivalent of ``RunEngineTool`` for the
LLM to call.
"""

from __future__ import annotations

import json
from typing import Any

from agents.post_processor.agent.tools.base import Tool


_ENGINE_NAMES = (
    "mgipsim", "neuromotion", "pulse", "virtualhome", "wimusim", "wimusim_auto", "wimusim_auto_addendum",
    "utu_biosignal", "utu_biosignal_auto",
)


class ReadEngineParametersTool(Tool):
    """Pretty-print a single engine's PARAMETERS.json for LLM consumption."""

    name = "read_engine_parameters"
    description = (
        "Read a simulation engine's PARAMETERS.json. Returns every parameter "
        "with its type, range, options, default, priority, dependencies, and "
        "item_schema (for complex array[object] types). Call at most once per "
        "run — the output is verbose."
    )

    @property
    def parameters(self) -> dict[str, Any]:
        return {
            "type": "object",
            "properties": {
                "engine_name": {
                    "type": "string",
                    "description": "Engine whose schema to return.",
                    "enum": list(_ENGINE_NAMES),
                }
            },
            "required": ["engine_name"],
        }

    async def execute(self, engine_name: str, **_: Any) -> str:
        return format_engine_schema(engine_name)


def format_engine_schema(engine_name: str) -> str:
    """Load and pretty-print an engine's PARAMETERS.json for LLM consumption.

    Used both by :class:`ReadEngineParametersTool` and by sub-agents that
    pre-inject the schema into their user prompt.
    """
    try:
        from engines import EngineRegistry
        schema = EngineRegistry.get_parameters_schema(engine_name)
    except Exception as exc:
        return f"Error reading parameters for '{engine_name}': {exc}"

    return _format_schema(engine_name, schema)


def _format_schema(engine_name: str, schema: dict[str, Any]) -> str:
    lines = [
        f"Engine: {schema.get('engine', engine_name)}",
        f"Version: {schema.get('version', '?')}",
        f"Modality: {schema.get('modality', '?')}",
        f"Description: {schema.get('description', '')}",
        f"Modality details: {schema.get('modality_description', '')}",
        "",
    ]

    # cohort_paths hint (mgipsim) is load-bearing — print it.
    cp = schema.get("cohort_paths")
    if cp:
        lines.append("COHORT PATHS (mutually exclusive):")
        lines.append(json.dumps(cp, indent=2))
        lines.append("")

    lines.append("PARAMETERS:")
    lines.append("")
    for name, spec in schema.get("parameters", {}).items():
        priority = spec.get("priority", "advanced")
        ptype = spec.get("type", "?")
        group = spec.get("group", "")
        lines.append(f"  {name} ({ptype}, priority={priority}, group={group}):")
        lines.append(f"    Description: {spec.get('description', '')}")
        if "range" in spec:
            unit = spec.get("unit", "")
            lines.append(f"    Range: {spec['range']} {unit}".rstrip())
        if "options" in spec:
            lines.append(f"    Options: {spec['options']}")
        if spec.get("default") is not None:
            lines.append(f"    Default: {json.dumps(spec['default'])}")
        if "agent_hint" in spec:
            lines.append(f"    Hint: {spec['agent_hint']}")
        if "depends_on" in spec:
            lines.append(f"    Active when: {spec['depends_on']}")
        if "conflicts_with" in spec:
            lines.append(f"    Conflicts with: {spec['conflicts_with']}")
        if "item_schema" in spec:
            lines.append(f"    Item schema: {json.dumps(spec['item_schema'], indent=6)}")
        lines.append("")

    hints = schema.get("routing_hints", {})
    if hints:
        lines.append("ROUTING HINTS:")
        if "keywords" in hints:
            lines.append(f"  Keywords: {', '.join(hints['keywords'])}")
        if "signal_types" in hints:
            lines.append(f"  Signal types: {', '.join(hints['signal_types'])}")
        lines.append("")

    return "\n".join(lines)
