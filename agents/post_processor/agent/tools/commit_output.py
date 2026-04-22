"""``commit_output`` tool — Reporter's exit."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from pydantic import ValidationError

from agents.post_processor.agent.slot_schemas import OutputArtifact
from agents.post_processor.agent.tools.base import Tool

if TYPE_CHECKING:
    from agents.post_processor.agent.blackboard import Blackboard


class CommitOutputTool(Tool):
    """Replace-commit an ``OutputArtifact`` into ``bb.output``."""

    name = "commit_output"
    description = (
        "Commit the final saved-output manifest. Reporter calls this after "
        "save_processed (and optionally export_report). verdict_at_save "
        "must be GOOD or IMPROVE_MORE (FAIL verdicts never reach Reporter)."
    )

    def __init__(self, bb: "Blackboard") -> None:
        self._bb = bb

    @property
    def parameters(self) -> dict[str, Any]:
        return {
            "type": "object",
            "properties": {
                "output_path": {"type": "string"},
                "report_path": {
                    "type": ["string", "null"],
                    "description": "Optional path to rendered realism report.",
                },
                "format": {
                    "type": "string",
                    "enum": ["npz", "json"],
                },
                "modification_count": {"type": "integer"},
                "verdict_at_save": {
                    "type": "string",
                    "enum": ["GOOD", "IMPROVE_MORE"],
                },
            },
            "required": [
                "output_path",
                "format",
                "modification_count",
                "verdict_at_save",
            ],
        }

    async def execute(self, **kwargs: Any) -> str:
        try:
            artifact = OutputArtifact.model_validate(kwargs)
        except ValidationError as e:
            return f"Error: OutputArtifact validation failed:\n{e}"

        self._bb.commit("output", artifact, agent="reporter")
        return (
            f"Committed output (revision={self._bb.output.revision}, "
            f"path={artifact.output_path}, "
            f"modifications={artifact.modification_count}, "
            f"verdict={artifact.verdict_at_save})."
        )
