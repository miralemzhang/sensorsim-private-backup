"""Tools for parameter generation and self-reflection."""

from __future__ import annotations

import json
import logging
from typing import Any

from agents.post_processor.agent.tools.base import Tool

logger = logging.getLogger(__name__)

# Required checklist domains per engine
_REQUIRED_CHECKS = {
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
}


class GenerateParamsTool(Tool):
    """Validate and store a parameter set for a simulation engine."""

    name = "generate_params"
    description = (
        "Validate and store a parameter set for an engine. "
        "The parameters are validated against PARAMETERS.json schema (type, range, options). "
        "Include a rationale explaining each non-default parameter choice."
    )

    def __init__(self, sim_data: dict[str, Any]) -> None:
        self._sim_data = sim_data

    @property
    def parameters(self) -> dict[str, Any]:
        return {
            "type": "object",
            "properties": {
                "engine_name": {
                    "type": "string",
                    "description": "Engine: 'mgipsim', 'neuromotion', or 'pulse'",
                    "enum": ["mgipsim", "neuromotion", "pulse"],
                },
                "params": {
                    "type": "object",
                    "description": "Parameter dict to pass to the engine",
                },
                "rationale": {
                    "type": "string",
                    "description": (
                        "Medical/physiological rationale for each non-default "
                        "parameter choice."
                    ),
                },
            },
            "required": ["engine_name", "params", "rationale"],
        }

    async def execute(
        self,
        engine_name: str,
        params: dict | str = "",
        rationale: str = "",
        **_: Any,
    ) -> str:
        if isinstance(params, str):
            try:
                params = json.loads(params) if params else {}
            except json.JSONDecodeError:
                return f"Error: params must be valid JSON, got: {params!r}"

        if not isinstance(params, dict):
            return f"Error: params must be a dict, got {type(params).__name__}"

        if not rationale:
            return "Error: rationale is required. Explain each non-default parameter choice."

        # Validate against engine schema
        try:
            from engines import EngineRegistry

            engine = EngineRegistry.get(engine_name)
            validated = engine.validate_params(params)
        except ValueError as e:
            return f"Validation error: {e}\n\nPlease fix the parameter and try again."
        except Exception as e:
            return f"Error validating params for '{engine_name}': {e}"

        # Narrative-vs-params consistency check (mgipsim only). Catches the
        # common failure mode where the LLM writes a low-carb narrative but
        # leaves engine carb_range defaults unchanged. The check needs the
        # narrative text from generate_narrative which lands at
        # self._sim_data["narrative"].
        if engine_name == "mgipsim":
            from agents.simulator.agent.tools.commit_params import (
                _carb_consistency_error,
            )
            narrative_text = self._sim_data.get("narrative", "") or ""
            err = _carb_consistency_error(validated, narrative_text)
            if err:
                return f"Validation error: {err}\n\nPlease fix the params and call generate_params again."

        # Store in shared data
        self._sim_data.setdefault("param_sets", []).append({
            "engine_name": engine_name,
            "params": validated,
            "raw_params": params,
            "rationale": rationale,
        })
        # Also store the latest as the active param set
        self._sim_data["active_params"] = validated
        self._sim_data["active_engine"] = engine_name
        self._sim_data["rationale"] = rationale

        # Show what was validated (including defaults that were filled in)
        lines = [
            f"Parameters validated for engine '{engine_name}'.",
            f"",
            f"Validated parameters ({len(validated)} total):",
        ]
        for key, val in sorted(validated.items()):
            marker = ""
            if key not in params:
                marker = " (default)"
            elif params.get(key) != val:
                marker = " (coerced)"
            lines.append(f"  {key}: {json.dumps(val, default=str)}{marker}")

        lines.append(f"\nRationale: {rationale[:500]}")

        return "\n".join(lines)


class ReflectParamsTool(Tool):
    """Self-reflect on whether the generated parameter set is realistic."""

    name = "reflect_params"
    description = (
        "Self-reflect on whether the generated parameter set is physiologically realistic. "
        "Provide a checklist with pass/fail for each domain-specific check. "
        "Required checks depend on the engine type."
    )

    def __init__(self, sim_data: dict[str, Any]) -> None:
        self._sim_data = sim_data

    @property
    def parameters(self) -> dict[str, Any]:
        return {
            "type": "object",
            "properties": {
                "engine_name": {
                    "type": "string",
                    "description": "Engine: 'mgipsim', 'neuromotion', or 'pulse'",
                },
                "narrative": {
                    "type": "string",
                    "description": "The subject narrative being evaluated",
                },
                "params": {
                    "type": "object",
                    "description": "The parameter set being evaluated",
                },
                "checklist": {
                    "type": "object",
                    "description": (
                        "Reflection checklist: {check_name: {pass: bool, evidence: str, concern: str}}. "
                        "Each check must have 'pass' (bool), 'evidence' (supporting data), "
                        "and 'concern' (empty string if pass, otherwise description of issue)."
                    ),
                },
            },
            "required": ["engine_name", "narrative", "params", "checklist"],
        }

    async def execute(
        self,
        engine_name: str,
        narrative: str = "",
        params: dict | str = "",
        checklist: dict | str = "",
        **_: Any,
    ) -> str:
        if isinstance(params, str):
            try:
                params = json.loads(params) if params else {}
            except json.JSONDecodeError:
                params = {}
        if isinstance(checklist, str):
            try:
                checklist = json.loads(checklist) if checklist else {}
            except json.JSONDecodeError:
                return f"Error: checklist must be valid JSON, got: {checklist!r}"

        if not isinstance(checklist, dict):
            return f"Error: checklist must be a dict, got {type(checklist).__name__}"

        if not checklist:
            return "Error: checklist is empty. Provide at least the required checks for this engine."

        # Validate required checks
        required = _REQUIRED_CHECKS.get(engine_name, [])
        missing = [c for c in required if c not in checklist]
        if missing:
            return (
                f"Error: Missing required checks for {engine_name}: {missing}\n"
                f"Required checks: {required}\n"
                f"Provided checks: {list(checklist.keys())}"
            )

        # Validate checklist format and check for empty evidence
        issues = []
        passed = 0
        failed = 0
        empty_evidence = []

        for check_name, check_data in checklist.items():
            if not isinstance(check_data, dict):
                issues.append(f"  {check_name}: must be a dict with 'pass', 'evidence', 'concern'")
                continue
            if "pass" not in check_data:
                issues.append(f"  {check_name}: missing 'pass' field")
                continue

            is_pass = check_data["pass"]
            evidence = check_data.get("evidence", "")
            concern = check_data.get("concern", "")

            if is_pass:
                passed += 1
            else:
                failed += 1

            if not evidence or len(str(evidence)) < 5:
                empty_evidence.append(check_name)

        if issues:
            return "Checklist format errors:\n" + "\n".join(issues)

        # Store reflection
        reflection = {
            "engine_name": engine_name,
            "checklist": checklist,
            "passed": passed,
            "failed": failed,
            "overall_pass": failed == 0,
        }
        self._sim_data["reflection"] = reflection

        # Build result
        lines = [
            f"Reflection result for {engine_name}:",
            f"  Checks passed: {passed}/{passed + failed}",
            f"  Overall: {'PASS' if failed == 0 else 'FAIL'}",
            "",
        ]

        if empty_evidence:
            lines.append(f"  Warning: Checks with missing/short evidence: {empty_evidence}")
            lines.append("  Consider providing more detailed evidence for each check.")
            lines.append("")

        for check_name, check_data in checklist.items():
            if not isinstance(check_data, dict):
                continue
            status = "PASS" if check_data.get("pass") else "FAIL"
            evidence = check_data.get("evidence", "")
            concern = check_data.get("concern", "")

            lines.append(f"  [{status}] {check_name}")
            if evidence:
                lines.append(f"    Evidence: {str(evidence)[:200]}")
            if concern:
                lines.append(f"    Concern: {str(concern)[:200]}")

        if failed > 0:
            lines.append("")
            lines.append(
                "RECOMMENDATION: Revise parameters to address failed checks, "
                "then call generate_params again followed by reflect_params."
            )

        return "\n".join(lines)
