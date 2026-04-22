"""commit_execution — Executor's exit tool."""

from __future__ import annotations

import json
from typing import TYPE_CHECKING, Any

from pydantic import ValidationError

from agents.post_processor.agent.tools.base import Tool
from agents.simulator.agent.slot_schemas import ExecutionArtifact

if TYPE_CHECKING:
    from agents.simulator.agent.blackboard import Blackboard


class CommitExecutionTool(Tool):
    name = "commit_execution"
    description = (
        "Commit the engine-execution result (output_path, signals_summary, "
        "duration, param_record_path) to the blackboard. This is the "
        "Executor sub-agent's exit tool."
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
                "output_path": {
                    "type": "string",
                    "description": "Path to the simulation output file written by run_engine.",
                },
                "signals_summary": {
                    "type": "object",
                    "description": "{signal_name: {min, max, mean, std}} per channel.",
                },
                "duration_seconds": {
                    "type": "number",
                    "description": "Simulated duration in seconds (from result.time).",
                },
                "param_record_path": {
                    "type": "string",
                    "description": "Path to the saved param_history JSON record.",
                },
            },
            "required": [
                "engine_name", "output_path", "signals_summary",
                "duration_seconds", "param_record_path",
            ],
        }

    async def execute(self, **kwargs: Any) -> str:
        signals = kwargs.get("signals_summary")
        if isinstance(signals, str):
            try:
                kwargs["signals_summary"] = json.loads(signals) if signals else {}
            except json.JSONDecodeError:
                return f"Error: signals_summary must be a JSON object, got: {signals!r}"

        try:
            artifact = ExecutionArtifact.model_validate(kwargs)
        except ValidationError as e:
            return f"Error: validation failed:\n{e}"

        self._bb.commit("execution", artifact, agent="executor")
        return (
            f"Committed execution to blackboard "
            f"(revision={self._bb.execution.revision}, "
            f"output={artifact.output_path}, "
            f"signals={list(artifact.signals_summary.keys())})."
        )
