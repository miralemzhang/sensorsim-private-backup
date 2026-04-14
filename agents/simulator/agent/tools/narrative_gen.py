"""Tool for storing generated narratives."""

from __future__ import annotations

import json
import logging
from typing import Any

from agents.post_processor.agent.tools.base import Tool

logger = logging.getLogger(__name__)

_REQUIRED_PROFILE_FIELDS = {"age", "sex"}


class GenerateNarrativeTool(Tool):
    """Store a generated subject narrative and structured profile."""

    name = "generate_narrative"
    description = (
        "Store a realistic subject narrative and structured profile for the simulation scenario. "
        "The LLM should compose the narrative text and subject_profile before calling this tool."
    )

    def __init__(self, sim_data: dict[str, Any]) -> None:
        self._sim_data = sim_data

    @property
    def parameters(self) -> dict[str, Any]:
        return {
            "type": "object",
            "properties": {
                "modality": {
                    "type": "string",
                    "description": "Target modality: 'cgm', 'emg', or 'ecg_vitals'",
                    "enum": ["cgm", "emg", "ecg_vitals"],
                },
                "narrative_text": {
                    "type": "string",
                    "description": (
                        "Full narrative describing the virtual subject and scenario. "
                        "Include: age, sex, medical history, current situation, "
                        "activity/meal plan, monitoring context."
                    ),
                },
                "subject_profile": {
                    "type": "object",
                    "description": (
                        "Structured subject metadata: age (int), sex (str), "
                        "weight_kg (float), height_cm (float), conditions (list), "
                        "activity_level (str), etc."
                    ),
                },
                "user_constraints": {
                    "type": "string",
                    "description": "Original user requirements or constraints (for provenance)",
                },
            },
            "required": ["modality", "narrative_text", "subject_profile"],
        }

    async def execute(
        self,
        modality: str,
        narrative_text: str,
        subject_profile: dict | str = "",
        user_constraints: str = "",
        **_: Any,
    ) -> str:
        # Parse subject_profile if string
        if isinstance(subject_profile, str):
            try:
                subject_profile = json.loads(subject_profile) if subject_profile else {}
            except json.JSONDecodeError:
                return f"Error: subject_profile must be valid JSON, got: {subject_profile!r}"

        if not isinstance(subject_profile, dict):
            return f"Error: subject_profile must be a dict, got {type(subject_profile).__name__}"

        # Validate minimum fields
        missing = _REQUIRED_PROFILE_FIELDS - set(subject_profile.keys())
        if missing:
            return f"Error: subject_profile missing required fields: {missing}. Must include at least 'age' and 'sex'."

        if not narrative_text or len(narrative_text) < 20:
            return "Error: narrative_text is too short. Provide a detailed subject description (at least a few sentences)."

        # Store in shared data
        self._sim_data["modality"] = modality
        self._sim_data["narrative"] = narrative_text
        self._sim_data["subject_profile"] = subject_profile
        self._sim_data["user_constraints"] = user_constraints

        # Map modality to engine name
        modality_to_engine = {
            "cgm": "mgipsim",
            "emg": "neuromotion",
            "ecg_vitals": "pulse",
        }
        self._sim_data["engine_name"] = modality_to_engine.get(modality, modality)

        age = subject_profile.get("age", "?")
        sex = subject_profile.get("sex", "?")
        conditions = subject_profile.get("conditions", [])
        cond_str = f", conditions: {conditions}" if conditions else ""

        return (
            f"Narrative stored for {modality} simulation.\n"
            f"Subject: {age}yo {sex}{cond_str}\n"
            f"Engine: {self._sim_data['engine_name']}\n"
            f"Narrative length: {len(narrative_text)} chars\n"
            f"Profile fields: {list(subject_profile.keys())}"
        )
