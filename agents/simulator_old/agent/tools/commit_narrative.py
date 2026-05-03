"""commit_narrative — Narrator's exit tool.

Replaces the legacy ``generate_narrative`` tool. Validation is moved into the
``NarrativeArtifact`` pydantic model (age+sex required, narrative_text ≥ 20
chars), so this tool is a thin commit wrapper.
"""

from __future__ import annotations

import json
from typing import TYPE_CHECKING, Any

from pydantic import ValidationError

from agents.post_processor.agent.tools.base import Tool
from agents.simulator.agent.slot_schemas import NarrativeArtifact

if TYPE_CHECKING:
    from agents.simulator.agent.blackboard import Blackboard


class CommitNarrativeTool(Tool):
    name = "commit_narrative"
    description = (
        "Commit the narrative_text + structured subject_profile to the "
        "blackboard. subject_profile MUST include age and sex. "
        "This is the Narrator sub-agent's exit tool."
    )

    def __init__(self, blackboard: "Blackboard") -> None:
        self._bb = blackboard

    @property
    def parameters(self) -> dict[str, Any]:
        return {
            "type": "object",
            "properties": {
                "narrative_text": {
                    "type": "string",
                    "description": (
                        "Full narrative describing the virtual subject and "
                        "scenario (≥20 chars). Include age, sex, medical "
                        "history, current situation, activity/meal plan, "
                        "monitoring context."
                    ),
                },
                "subject_profile": {
                    "type": "object",
                    "description": (
                        "Structured subject metadata. REQUIRED keys: age (int), "
                        "sex (str). Common optional keys: weight_kg, height_cm, "
                        "conditions (list), activity_level, medications (list)."
                    ),
                },
                "user_constraints": {
                    "type": "string",
                    "description": "Original user requirements (for provenance).",
                },
            },
            "required": ["narrative_text", "subject_profile"],
        }

    async def execute(self, **kwargs: Any) -> str:
        # LLMs sometimes stringify dicts — accept JSON strings for subject_profile.
        profile = kwargs.get("subject_profile")
        if isinstance(profile, str):
            try:
                kwargs["subject_profile"] = json.loads(profile) if profile else {}
            except json.JSONDecodeError:
                return f"Error: subject_profile must be a JSON object, got: {profile!r}"

        try:
            artifact = NarrativeArtifact.model_validate(kwargs)
        except ValidationError as e:
            return f"Error: validation failed:\n{e}"

        self._bb.commit("narrative", artifact, agent="narrator")
        age = artifact.subject_profile.get("age", "?")
        sex = artifact.subject_profile.get("sex", "?")
        return (
            f"Committed narrative to blackboard (revision={self._bb.narrative.revision}). "
            f"Subject: {age}yo {sex}, narrative_len={len(artifact.narrative_text)} chars."
        )
