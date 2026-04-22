"""commit_critique — Critic's exit tool.

Replaces the legacy ``reflect_params`` tool. The required-checks matrix is
preserved verbatim (mgipsim/neuromotion/pulse) and extended with sensible
defaults for wimusim and virtualhome.
"""

from __future__ import annotations

import json
from typing import TYPE_CHECKING, Any

from pydantic import ValidationError

from agents.post_processor.agent.tools.base import Tool
from agents.simulator.agent.slot_schemas import CritiqueArtifact

if TYPE_CHECKING:
    from agents.simulator.agent.blackboard import Blackboard


# Required checklist domains per engine (preserved from param_gen._REQUIRED_CHECKS).
_REQUIRED_CHECKS: dict[str, list[str]] = {
    "mgipsim": [
        "meal_timing",
        "carb_amounts",
        "insulin_regimen",
        "weight_age_consistency",
        "simulation_duration",
    ],
    "neuromotion": [
        "muscle_movement_match",
        "excitation_profile",
        "pose_sequence",
        "duration_feasibility",
    ],
    "pulse": [
        "baseline_vitals",
        "channel_selection",
        "duration_adequacy",
    ],
    "wimusim": [
        "motion_plausibility",
        "sensor_placement",
        "duration_adequacy",
    ],
    "virtualhome": [
        "verb_sequence",
        "room_consistency",
        "duration_adequacy",
    ],
}


class CommitCritiqueTool(Tool):
    name = "commit_critique"
    description = (
        "Commit the Critic's verdict + checklist to the blackboard. "
        "Each check must have {pass: bool, evidence: str, concern: str}. "
        "verdict ∈ {PASS, REVISE, FAIL}. If REVISE, populate revision_target."
    )

    def __init__(self, blackboard: "Blackboard") -> None:
        self._bb = blackboard

    @property
    def parameters(self) -> dict[str, Any]:
        return {
            "type": "object",
            "properties": {
                "verdict": {
                    "type": "string",
                    "enum": ["PASS", "REVISE", "FAIL"],
                },
                "checklist": {
                    "type": "object",
                    "description": (
                        "{check_name: {pass: bool, evidence: str, concern: str}}. "
                        "Required checks depend on the engine — see system prompt."
                    ),
                },
                "concerns": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "High-level concerns (free text, optional).",
                },
                "revision_target": {
                    "type": "string",
                    "enum": ["none", "params", "narrative", "both"],
                    "description": (
                        "Required when verdict=REVISE. Forbidden when verdict ∈ {PASS, FAIL}."
                    ),
                },
                "revision_suggestions": {
                    "type": "string",
                    "description": "Concrete fix suggestions for the next revise cycle.",
                },
            },
            "required": ["verdict", "checklist"],
        }

    async def execute(self, **kwargs: Any) -> str:
        # LLMs sometimes pass stringified checklist.
        checklist = kwargs.get("checklist")
        if isinstance(checklist, str):
            try:
                kwargs["checklist"] = json.loads(checklist) if checklist else {}
            except json.JSONDecodeError:
                return f"Error: checklist must be a JSON object, got: {checklist!r}"

        kwargs.setdefault("concerns", [])
        kwargs.setdefault("revision_target", "none")
        kwargs.setdefault("revision_suggestions", "")

        try:
            artifact = CritiqueArtifact.model_validate(kwargs)
        except ValidationError as e:
            return f"Error: validation failed:\n{e}"

        # Engine-specific required-check enforcement.
        engine_name = self._bb.request.get("engine_name", "")
        required = _REQUIRED_CHECKS.get(engine_name, [])
        provided = list(artifact.checklist.keys())
        missing = [c for c in required if c not in provided]
        if missing:
            return (
                f"Error: missing required checks for engine '{engine_name}': {missing}.\n"
                f"Required: {required}\nProvided: {provided}"
            )

        # Each check must be a dict with pass + evidence.
        bad_format: list[str] = []
        for name, check in artifact.checklist.items():
            if not isinstance(check, dict) or "pass" not in check:
                bad_format.append(name)
        if bad_format:
            return (
                f"Error: malformed check entries (need {{pass, evidence, concern}}): "
                f"{bad_format}"
            )

        self._bb.commit("critique", artifact, agent="critic")
        return (
            f"Committed critique to blackboard "
            f"(revision={self._bb.critique.revision}, verdict={artifact.verdict}, "
            f"target={artifact.revision_target})."
        )
