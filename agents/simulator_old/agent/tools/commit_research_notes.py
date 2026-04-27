"""commit_research_notes — Researcher's exit tool."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from pydantic import ValidationError

from agents.post_processor.agent.tools.base import Tool
from agents.simulator.agent.slot_schemas import ResearchNotes

if TYPE_CHECKING:
    from agents.simulator.agent.blackboard import Blackboard


class CommitResearchNotesTool(Tool):
    name = "commit_research_notes"
    description = "Commit the ResearchNotes produced by the Researcher sub-agent."

    def __init__(self, blackboard: "Blackboard") -> None:
        self._bb = blackboard

    @property
    def parameters(self) -> dict[str, Any]:
        return {
            "type": "object",
            "properties": {
                "topics_investigated": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "Subset of bb.scout.data.research_topics that were actually investigated.",
                },
                "findings": {
                    "type": "string",
                    "description": "1–3 paragraph summary of findings, ≥50 chars.",
                },
                "sources": {
                    "type": "array",
                    "items": {"type": "object"},
                    "description": "Optional list of {title, url, snippet} dicts.",
                },
            },
            "required": ["topics_investigated", "findings"],
        }

    async def execute(self, **kwargs: Any) -> str:
        kwargs.setdefault("sources", [])
        try:
            artifact = ResearchNotes.model_validate(kwargs)
        except ValidationError as e:
            return f"Error: validation failed:\n{e}"
        self._bb.commit("research", artifact, agent="researcher")
        return (
            f"Committed research_notes to blackboard "
            f"(revision={self._bb.research.revision}, topics={len(artifact.topics_investigated)})."
        )
