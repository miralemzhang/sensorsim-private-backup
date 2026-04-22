"""Pydantic v2 slot artifact schemas for the simulator Blackboard.

Every sub-agent exits by writing one of these models into its slot via a
commit tool. The commit tools validate the LLM-provided kwargs against these
schemas, so any "wrote to wrong key" or "wrong type" error is caught at
commit time, not at run time.
"""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field, model_validator


EngineName = Literal["mgipsim", "neuromotion", "pulse", "wimusim", "virtualhome"]


class ScenarioBrief(BaseModel):
    engine_name: EngineName
    modality: str
    channels: list[str] | None = None
    user_query: str = ""
    needs_research: bool
    research_topics: list[str] = Field(default_factory=list)
    dedup_analysis: str
    scenario_summary: str

    @model_validator(mode="after")
    def _research_topics_iff_needs_research(self) -> "ScenarioBrief":
        if self.needs_research and not self.research_topics:
            raise ValueError("needs_research=True requires research_topics")
        if not self.needs_research and self.research_topics:
            raise ValueError("needs_research=False forbids research_topics")
        return self


class ResearchNotes(BaseModel):
    topics_investigated: list[str] = Field(min_length=1)
    findings: str = Field(min_length=50)
    sources: list[dict] = Field(default_factory=list)


class NarrativeArtifact(BaseModel):
    narrative_text: str = Field(min_length=20)
    subject_profile: dict
    user_constraints: str = ""

    @model_validator(mode="after")
    def _require_age_sex(self) -> "NarrativeArtifact":
        required = {"age", "sex"}
        missing = required - set(self.subject_profile.keys())
        if missing:
            raise ValueError(
                f"subject_profile missing required fields: {sorted(missing)}"
            )
        return self


class ParameterArtifact(BaseModel):
    """Pydantic-validated parameter artifact.

    Engine-level validation (EngineRegistry.get(engine).validate_params) is
    intentionally *not* done here — the commit tool calls that externally to
    avoid importing EngineRegistry at schema-definition time.
    """

    engine_name: EngineName
    params: dict
    rationale: str = Field(min_length=80)
    non_default_keys: list[str] = Field(default_factory=list)


class CritiqueArtifact(BaseModel):
    verdict: Literal["PASS", "REVISE", "FAIL"]
    checklist: dict
    concerns: list[str] = Field(default_factory=list)
    revision_target: Literal["none", "params", "narrative", "both"] = "none"
    revision_suggestions: str = ""

    @model_validator(mode="after")
    def _revision_fields_match_verdict(self) -> "CritiqueArtifact":
        if self.verdict == "REVISE" and self.revision_target == "none":
            raise ValueError("verdict=REVISE requires a non-'none' revision_target")
        if self.verdict in ("PASS", "FAIL") and self.revision_target != "none":
            raise ValueError(
                f"verdict={self.verdict} forbids a revision_target"
            )
        return self


class ExecutionArtifact(BaseModel):
    engine_name: EngineName
    output_path: str
    signals_summary: dict
    duration_seconds: float
    param_record_path: str
