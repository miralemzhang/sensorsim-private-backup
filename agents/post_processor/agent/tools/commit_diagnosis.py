"""``commit_diagnosis`` tool — Diagnostician's exit."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from pydantic import ValidationError

from agents.post_processor.agent.slot_schemas import RealismReport
from agents.post_processor.agent.tools.base import Tool

if TYPE_CHECKING:
    from agents.post_processor.agent.blackboard import Blackboard


class CommitDiagnosisTool(Tool):
    """Replace-commit a ``RealismReport`` into ``bb.diagnosis``."""

    name = "commit_diagnosis"
    description = (
        "Commit the ranked list of realism deficiencies. Each Deficiency "
        "must include signal_name, signal_type, severity, category, "
        "evidence, and recommended_modification. ids are auto-assigned."
    )

    def __init__(self, bb: "Blackboard") -> None:
        self._bb = bb

    @property
    def parameters(self) -> dict[str, Any]:
        return {
            "type": "object",
            "properties": {
                "deficiencies": {
                    "type": "array",
                    "description": (
                        "List of Deficiency objects. Each object: "
                        "signal_name, signal_type, severity (minor/moderate/severe), "
                        "category (dynamics/drift/noise/artifact/other/report_only), "
                        "evidence, recommended_modification, recommended_params."
                    ),
                    "items": {"type": "object"},
                },
                "summary": {
                    "type": "string",
                    "description": "Human-readable diagnosis summary (>= 40 chars).",
                },
                "compared_references": {
                    "type": "array",
                    "description": "Optional list of reference files/sources consulted.",
                    "items": {"type": "string"},
                },
            },
            "required": ["deficiencies", "summary"],
        }

    async def execute(
        self,
        deficiencies: list[dict] | None = None,
        summary: str = "",
        compared_references: list[str] | None = None,
        **_: Any,
    ) -> str:
        try:
            artifact = RealismReport(
                deficiencies=deficiencies or [],
                summary=summary,
                compared_references=compared_references or [],
            )
        except ValidationError as e:
            return f"Error: RealismReport validation failed:\n{e}"

        self._bb.commit("diagnosis", artifact, agent="diagnostician")
        return (
            f"Committed diagnosis (revision={self._bb.diagnosis.revision}, "
            f"{len(artifact.deficiencies)} deficiencies)."
        )
