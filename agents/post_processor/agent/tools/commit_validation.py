"""``commit_validation`` tool — Validator's exit."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from pydantic import ValidationError

from agents.post_processor.agent.slot_schemas import ValidationReport
from agents.post_processor.agent.tools.base import Tool

if TYPE_CHECKING:
    from agents.post_processor.agent.blackboard import Blackboard


class CommitValidationTool(Tool):
    """Replace-commit a ``ValidationReport`` into ``bb.validation``."""

    name = "commit_validation"
    description = (
        "Commit the adversarial validation verdict (GOOD / IMPROVE_MORE / "
        "FAIL), before_after metrics, remaining concerns and a score 0-1."
    )

    def __init__(self, bb: "Blackboard") -> None:
        self._bb = bb

    @property
    def parameters(self) -> dict[str, Any]:
        return {
            "type": "object",
            "properties": {
                "verdict": {
                    "type": "string",
                    "enum": ["GOOD", "IMPROVE_MORE", "FAIL"],
                },
                "before_after": {
                    "type": "object",
                    "description": (
                        "Dict keyed by signal_name. Each value is an object "
                        "with before and after stats."
                    ),
                },
                "remaining_concerns": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "Required for FAIL; list any unresolved issues.",
                },
                "improvement_score": {
                    "type": "number",
                    "description": "0.0-1.0 overall realism improvement score.",
                },
                "summary": {
                    "type": "string",
                    "description": "Human-readable summary (>= 40 chars).",
                },
            },
            "required": [
                "verdict",
                "before_after",
                "improvement_score",
                "summary",
            ],
        }

    async def execute(
        self,
        verdict: str,
        before_after: dict | None = None,
        remaining_concerns: list[str] | None = None,
        improvement_score: float = 0.0,
        summary: str = "",
        **_: Any,
    ) -> str:
        try:
            artifact = ValidationReport(
                verdict=verdict,  # type: ignore[arg-type]
                before_after=before_after or {},
                remaining_concerns=remaining_concerns or [],
                improvement_score=float(improvement_score),
                summary=summary,
            )
        except ValidationError as e:
            return f"Error: ValidationReport validation failed:\n{e}"

        self._bb.commit("validation", artifact, agent="validator")
        return (
            f"Committed validation (revision={self._bb.validation.revision}, "
            f"verdict={artifact.verdict}, "
            f"improvement_score={artifact.improvement_score:.2f})."
        )
