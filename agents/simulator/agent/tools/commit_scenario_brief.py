"""commit_scenario_brief — Scout's exit tool."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from pydantic import ValidationError

from agents.post_processor.agent.tools.base import Tool
from agents.simulator.agent.slot_schemas import ScenarioBrief

if TYPE_CHECKING:
    from agents.simulator.agent.blackboard import Blackboard


class CommitScenarioBriefTool(Tool):
    name = "commit_scenario_brief"
    description = (
        "Commit the ScenarioBrief produced by Scout. "
        "This is Scout's exit tool — after a successful commit, control "
        "returns to the Orchestrator."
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
                    "enum": ["mgipsim", "neuromotion", "pulse", "wimusim", "virtualhome"],
                    "description": "Must match bb.request['engine_name'].",
                },
                "modality": {"type": "string"},
                "channels": {"type": "array", "items": {"type": "string"}},
                "user_query": {"type": "string"},
                "needs_research": {"type": "boolean"},
                "research_topics": {"type": "array", "items": {"type": "string"}},
                "dedup_analysis": {"type": "string"},
                "scenario_summary": {"type": "string"},
            },
            "required": [
                "engine_name",
                "modality",
                "needs_research",
                "dedup_analysis",
                "scenario_summary",
            ],
        }

    async def execute(self, **kwargs: Any) -> str:
        # Coerce empty-string research_topics to []
        kwargs.setdefault("research_topics", [])
        try:
            artifact = ScenarioBrief.model_validate(kwargs)
        except ValidationError as e:
            return f"Error: validation failed:\n{e}"

        expected_engine = self._bb.request.get("engine_name")
        if expected_engine and artifact.engine_name != expected_engine:
            return (
                f"Error: engine_name mismatch — expected '{expected_engine}' "
                f"(from pre-resolved bb.request), got '{artifact.engine_name}'. "
                f"Do not dispute the pre-resolved engine."
            )

        self._bb.commit("scout", artifact, agent="scout")
        return (
            f"Committed scenario_brief to blackboard "
            f"(revision={self._bb.scout.revision}, needs_research={artifact.needs_research})."
        )
