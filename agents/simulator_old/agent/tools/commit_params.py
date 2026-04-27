"""commit_params — Parameterizer's exit tool.

Replaces the legacy ``generate_params`` tool. Two-stage validation:
  1. Pydantic ``ParameterArtifact`` (engine name, ≥80-char rationale, etc.).
  2. Engine-level ``EngineRegistry.get(engine).validate_params(...)``.

Both run inside ``execute`` so the LLM can see the error and revise inline.
"""

from __future__ import annotations

import json
from typing import TYPE_CHECKING, Any

from pydantic import ValidationError

from agents.post_processor.agent.tools.base import Tool
from agents.simulator.agent.slot_schemas import ParameterArtifact

if TYPE_CHECKING:
    from agents.simulator.agent.blackboard import Blackboard


class CommitParamsTool(Tool):
    name = "commit_params"
    description = (
        "Commit a validated parameter dict + rationale to the blackboard. "
        "The parameters are re-validated against the engine schema; any "
        "type/range/option violation will be returned as an error that you "
        "must fix before re-calling this tool."
    )

    def __init__(self, blackboard: "Blackboard") -> None:
        self._bb = blackboard

    @property
    def parameters(self) -> dict[str, Any]:
        return {
            "type": "object",
            "properties": {
                "engine_name": {
                    "type": "string",
                    "enum": [
                        "mgipsim", "neuromotion", "pulse", "wimusim", "virtualhome",
                    ],
                },
                "params": {
                    "type": "object",
                    "description": "Parameter dict to pass to the engine.",
                },
                "rationale": {
                    "type": "string",
                    "description": (
                        "Medical/physiological rationale for each non-default "
                        "parameter choice. Must be ≥80 chars."
                    ),
                },
                "non_default_keys": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "List of parameter keys you deliberately overrode.",
                },
            },
            "required": ["engine_name", "params", "rationale"],
        }

    async def execute(self, **kwargs: Any) -> str:
        # LLMs sometimes pass stringified params.
        params = kwargs.get("params")
        if isinstance(params, str):
            try:
                kwargs["params"] = json.loads(params) if params else {}
            except json.JSONDecodeError:
                return f"Error: params must be a JSON object, got: {params!r}"

        kwargs.setdefault("non_default_keys", [])

        # Stage 1: pydantic
        try:
            artifact = ParameterArtifact.model_validate(kwargs)
        except ValidationError as e:
            return f"Error: validation failed:\n{e}"

        # Stage 2: engine schema
        try:
            from engines import EngineRegistry
            engine = EngineRegistry.get(artifact.engine_name)
            validated = engine.validate_params(artifact.params)
        except ValueError as e:
            return (
                f"Error: engine validation failed for '{artifact.engine_name}': {e}\n"
                f"Revise the parameter and try again."
            )
        except Exception as e:
            return f"Error: engine validation raised: {e}"

        # Replace raw params with the engine-validated dict (defaults filled in).
        artifact = artifact.model_copy(update={"params": validated})

        expected_engine = self._bb.request.get("engine_name")
        if expected_engine and artifact.engine_name != expected_engine:
            return (
                f"Error: engine_name mismatch — expected '{expected_engine}' "
                f"(from pre-resolved bb.request), got '{artifact.engine_name}'."
            )

        self._bb.commit("params", artifact, agent="parameterizer")
        return (
            f"Committed params to blackboard "
            f"(revision={self._bb.params.revision}, {len(validated)} keys, "
            f"{len(artifact.non_default_keys)} non-default)."
        )
