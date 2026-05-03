"""commit_params — Parameterizer's exit tool.

Replaces the legacy ``generate_params`` tool. Two-stage validation:
  1. Pydantic ``ParameterArtifact`` (engine name, ≥80-char rationale, etc.).
  2. Engine-level ``EngineRegistry.get(engine).validate_params(...)``.

Both run inside ``execute`` so the LLM can see the error and revise inline.
"""

from __future__ import annotations

import json
import re
from typing import TYPE_CHECKING, Any

from pydantic import ValidationError

from agents.post_processor.agent.tools.base import Tool
from agents.simulator.agent.slot_schemas import ParameterArtifact

if TYPE_CHECKING:
    from agents.simulator.agent.blackboard import Blackboard


def _extract_narrative_total_carbs(narrative: str) -> tuple[float, float] | None:
    """Pull an explicit daily-total carb amount out of the narrative if present.

    Returns ``(low_g, high_g)`` when the narrative gives a clear total like
    ``"60-100 g/day"`` or ``"Total daily carbohydrate intake: ~80 g"``;
    returns ``None`` when no explicit total is mentioned (skip the check).
    """
    if not narrative:
        return None
    text = narrative
    # Pattern: explicit "Total daily carbohydrate ... X-Y g" or "X g/day"
    candidates: list[tuple[float, float]] = []
    for pat in (
        r"total\s+daily\s+carbohydrate[^.]*?(\d+)\s*[-–to]+\s*(\d+)\s*g",
        r"(\d+)\s*[-–to]+\s*(\d+)\s*g\s*(?:/day|\s+per\s+day|/d)",
        r"approximately\s+(\d+)\s*[-–to]+\s*(\d+)\s*g\s+(?:total|carb)",
        r"total\s+(?:daily\s+)?carbohydrate.*?(\d+)\s*[-–to]+\s*(\d+)\s*g",
    ):
        for m in re.finditer(pat, text, re.IGNORECASE | re.DOTALL):
            try:
                lo, hi = float(m.group(1)), float(m.group(2))
                if 10 < lo < hi < 1000:
                    candidates.append((lo, hi))
            except (ValueError, IndexError):
                continue
    if not candidates:
        return None
    # Return the one with the smallest midpoint (narrative-stated low-carb diets are
    # the cases where the LLM tends to leave engine defaults — those are what we
    # want to catch).
    return min(candidates, key=lambda r: (r[0] + r[1]) / 2)


def _carb_consistency_error(params: dict, narrative: str) -> str | None:
    """Return an error message if engine carb params wildly disagree with the
    narrative's stated daily-total carb range; otherwise ``None``.

    Tolerance: params midpoint must be within [0.5×, 2.0×] of narrative midpoint.
    """
    nar_range = _extract_narrative_total_carbs(narrative)
    if nar_range is None:
        return None
    nar_lo, nar_hi = nar_range
    total = params.get("total_carb_range")
    if not (isinstance(total, list) and len(total) == 2):
        meal_keys = (
            "breakfast_carb_range", "am_snack_carb_range", "lunch_carb_range",
            "pm_snack_carb_range", "dinner_carb_range",
        )
        meals = [params.get(k, [0, 0]) for k in meal_keys]
        meals = [m if isinstance(m, list) and len(m) == 2 else [0, 0] for m in meals]
        total = [sum(m[0] for m in meals), sum(m[1] for m in meals)]
    p_lo, p_hi = float(total[0]), float(total[1])
    nar_mid = (nar_lo + nar_hi) / 2.0
    p_mid = (p_lo + p_hi) / 2.0
    if nar_mid <= 0:
        return None
    ratio = p_mid / nar_mid
    if 0.5 <= ratio <= 2.0:
        return None
    return (
        f"narrative-vs-params CARB MISMATCH (ratio {ratio:.1f}x): the narrative "
        f"specifies a daily total of ~{nar_lo:.0f}-{nar_hi:.0f} g/day, but the "
        f"params imply ~{p_lo:.0f}-{p_hi:.0f} g/day. Update ALL of "
        f"breakfast_carb_range, lunch_carb_range, dinner_carb_range, "
        f"am_snack_carb_range, pm_snack_carb_range AND total_carb_range to sum "
        f"to the narrative-stated total. For example, if the narrative says "
        f"60-100 g/day total, set breakfast=[15,25], lunch=[20,30], dinner=[15,25], "
        f"snacks=[5,10] each, and total_carb_range=[60,100]. Do NOT leave the "
        f"engine defaults of [80,120] per main meal when the narrative specifies "
        f"a low-carb diet."
    )


class CommitParamsTool(Tool):
    name = "commit_params"
    description = (
        "Commit a validated parameter dict + rationale to the blackboard. "
        "The parameters are re-validated against the engine schema; any "
        "type/range/option violation will be returned as an error that you "
        "must fix before re-calling this tool."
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
                    "enum": [
                        "mgipsim", "neuromotion", "pulse", "wimusim", "virtualhome",
                    ],
                },
                "params": {
                    "type": "object",
                    "description": "Parameter dict to pass to the engine.",
                },
                "rationale": {
                    "type": "string",
                    "description": (
                        "Medical/physiological rationale for each non-default "
                        "parameter choice. Must be ≥80 chars."
                    ),
                },
                "non_default_keys": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "List of parameter keys you deliberately overrode.",
                },
            },
            "required": ["engine_name", "params", "rationale"],
        }

    async def execute(self, **kwargs: Any) -> str:
        # LLMs sometimes pass stringified params.
        params = kwargs.get("params")
        if isinstance(params, str):
            try:
                kwargs["params"] = json.loads(params) if params else {}
            except json.JSONDecodeError:
                return f"Error: params must be a JSON object, got: {params!r}"

        kwargs.setdefault("non_default_keys", [])

        # Stage 1: pydantic
        try:
            artifact = ParameterArtifact.model_validate(kwargs)
        except ValidationError as e:
            return f"Error: validation failed:\n{e}"

        # Stage 2: engine schema
        try:
            from engines import EngineRegistry
            engine = EngineRegistry.get(artifact.engine_name)
            validated = engine.validate_params(artifact.params)
        except ValueError as e:
            return (
                f"Error: engine validation failed for '{artifact.engine_name}': {e}\n"
                f"Revise the parameter and try again."
            )
        except Exception as e:
            return f"Error: engine validation raised: {e}"

        # Replace raw params with the engine-validated dict (defaults filled in).
        artifact = artifact.model_copy(update={"params": validated})

        # Stage 3 (mgipsim only): narrative-vs-params consistency.
        # The Parameterizer LLM will sometimes leave engine carb defaults in
        # place even when the narrative explicitly specifies a low-carb diet.
        # This deterministic check forces it to sync the two before committing.
        if artifact.engine_name == "mgipsim":
            narrative_data = self._bb.narrative.data
            narrative_text = ""
            if narrative_data is not None:
                # Pull whatever free-text scenario description is available.
                narrative_text = (
                    getattr(narrative_data, "narrative_text", None)
                    or getattr(narrative_data, "scenario_text", None)
                    or getattr(narrative_data, "narrative", None)
                    or str(narrative_data)
                )
            err = _carb_consistency_error(validated, narrative_text)
            if err:
                return f"Error: {err}"

        expected_engine = self._bb.request.get("engine_name")
        if expected_engine and artifact.engine_name != expected_engine:
            return (
                f"Error: engine_name mismatch — expected '{expected_engine}' "
                f"(from pre-resolved bb.request), got '{artifact.engine_name}'."
            )

        self._bb.commit("params", artifact, agent="parameterizer")
        return (
            f"Committed params to blackboard "
            f"(revision={self._bb.params.revision}, {len(validated)} keys, "
            f"{len(artifact.non_default_keys)} non-default)."
        )
