"""Stage 7 — reviser sub-agent (single-candidate, single LLM call, PATCH output).

Given the critic's suggestions, produces a *patch* (only the parameters
that change) which the pipeline applies to the current parameter dict.
The result — a full revised dict — is what the critic sees next round,
exactly as before; only the wire format changed. Measured on a live
utu batch: a revision changes 2 of 78 parameters (median) but the old
"emit the full dict" format cost ~1.5k output tokens and ~15 s per call.
Engine schema and the batch's domain-memory block are injected as cached
system blocks (no memory tools).
"""

from __future__ import annotations

import logging

import json
from typing import Any

from agents.post_processor.agent.tools.registry import ToolRegistry

logger = logging.getLogger(__name__)

from agents.simulator.deps import AgentDeps
from agents.simulator.sub_agents.base import CommitTool, SubAgentBase
from agents.simulator.sub_agents.critic import memory_system_block, schema_system_block


_SYSTEM_PROMPT = """\
You are the **reviser** sub-agent for a physiological / sensor simulation system.

Your job: given a candidate parameter set and the critic's specific
suggestions, produce the MINIMAL PATCH that addresses the flagged issues
without touching unaffected fields.

Workflow
--------
1. The ENGINE SCHEMA block (below) is AUTHORITATIVE for ranges / options /
   item_schema / dependencies. Use it to validate every change you make.
2. The DOMAIN MEMORY block (below) holds the relevant domain ranges for a
   sanity check. Only `[HARD]` rules are binding; `[SOFT]` rules are
   advisory. There are no memory tools.
3. Call `commit_patch` ONCE with:
     • `patch`  — an object mapping ONLY the parameters you change to their
       new values.
     • `remove` — list of parameter names to DROP (fields that must be
       absent when a gate flips). Never set a parameter to null: a null
       value is treated as "remove".
     • `diff_summary` — one short sentence.
   This is your only tool and your only turn. Do NOT re-emit unchanged
   parameters.

Rules
-----
- **Engine schema is AUTHORITATIVE.** If the critic's suggestions
  disagree with the schema (e.g. suggest verbs or syntax the schema does
  NOT list), treat the schema as ground truth and do NOT inject
  schema-invalid values. Memory is supplementary only.
- Every key in `patch` / `remove` MUST be a parameter name from the
  ENGINE SCHEMA; unknown keys are rejected.
- **Do not modify fields that the critic did NOT flag.** Your job is a
  precise patch — if a field was fine, leave it out.
- Do not introduce values the engine doesn't recognize. If the schema
  lists supported verbs / condition types / action types explicitly, stay
  within that list.
- Respect engine dependencies — e.g. when a gate flips off, list the
  fields that depend on it in `remove`.
- For `array[object]` parameters (e.g. `conditions`), the patch value is
  the COMPLETE new array for that one parameter.
"""


_COMMIT_SCHEMA = {
    "type": "object",
    "properties": {
        "patch": {
            "type": "object",
            "description": (
                "ONLY the parameters that change: {param_name: new_value}. "
                "Do not use null; to drop a field put it in `remove`."
            ),
        },
        "remove": {
            "type": "array",
            "items": {"type": "string"},
            "description": "Optional parameter names to delete outright.",
        },
        "diff_summary": {
            "type": "string",
            "description": "One-sentence summary of what was changed.",
        },
    },
    "required": ["patch"],
}


class ReviserAgent(SubAgentBase):
    name = "reviser"
    force_commit = True

    def __init__(
        self,
        deps: AgentDeps,
        *,
        engine_name: str,
        user_query: str,
        candidate_params: dict[str, Any],
        critic_reason: str,
        critic_suggestions: list[str],
        memory_block: str = "",
    ) -> None:
        super().__init__(deps)
        self._engine_name = engine_name
        self._user_query = user_query
        self._params = candidate_params
        self._critic_reason = critic_reason
        self._critic_suggestions = critic_suggestions
        self._memory_block = memory_block

    def build_system_prompt(self) -> list[str]:
        return [
            _SYSTEM_PROMPT,
            schema_system_block(self._engine_name),
            memory_system_block(self._memory_block),
        ]

    def build_user_prompt(self) -> str:
        suggestions_block = (
            "\n".join(f"- {s}" for s in self._critic_suggestions)
            or "(no specific suggestions; use critic reason as guidance)"
        )
        return (
            f"Engine: {self._engine_name}\n"
            f"User scenario query: {self._user_query!r}\n\n"
            f"Current parameters:\n{json.dumps(self._params, indent=2, default=str)}\n\n"
            f"Critic reason: {self._critic_reason}\n"
            f"Critic suggestions:\n{suggestions_block}\n\n"
            f"Emit the minimal patch via `commit_patch`."
        )

    def build_tools(self):
        registry = ToolRegistry()
        commit = CommitTool(
            name="commit_patch",
            description=(
                "Terminal tool: submit ONLY the changed parameters. The pipeline "
                "applies them to the current dict and re-submits the result to "
                "the critic."
            ),
            schema=_COMMIT_SCHEMA,
        )
        registry.register(commit)
        return registry, commit


def _clamp_to_schema(patch: dict[str, Any], schema) -> tuple[dict[str, Any], list[str], str | None]:
    """Clamp numeric patch values into their schema range (scalars and numeric
    arrays); a value outside a parameter's options is an error, not guessed.
    Returns ``(patch, clamped_keys, error)``."""
    if schema is None:
        return patch, [], None
    out = dict(patch)
    clamped: list[str] = []
    for k, v in patch.items():
        spec = getattr(schema, "parameters", {}).get(k)
        if spec is None or v is None:
            continue
        if spec.options and isinstance(v, (str, int, float, bool)) and v not in set(spec.options):
            return patch, clamped, f"patch sets {k}={v!r}, not one of its options {list(spec.options)}"
        if spec.range is None:
            continue
        lo, hi = float(spec.range[0]), float(spec.range[1])
        is_int = "int" in str(spec.type) and "float" not in str(spec.type)

        def cl(x):
            y = min(max(float(x), lo), hi)
            return int(round(y)) if is_int else y
        if isinstance(v, bool):
            continue
        if isinstance(v, (int, float)):
            if not lo <= float(v) <= hi:
                out[k] = cl(v); clamped.append(k)
        elif isinstance(v, list) and v and all(isinstance(x, (int, float)) and not isinstance(x, bool) for x in v):
            if any(not lo <= float(x) <= hi for x in v):
                out[k] = [cl(x) for x in v]; clamped.append(k)
    return out, clamped, None


def apply_patch(
    params: dict[str, Any],
    output: dict[str, Any] | None,
    *,
    known_params: set[str] | None = None,
    schema=None,
) -> tuple[dict[str, Any] | None, str | None]:
    """Apply a reviser commit payload to ``params``.

    Returns ``(revised_params, error)``. Accepts the current ``patch`` /
    ``remove`` format and, for backward compatibility, a full
    ``revised_params`` dict. Unknown parameter names (when
    ``known_params`` is given) are an error; an empty patch is an error
    (the reviser was asked to change something). With ``schema``, numeric
    values are clamped into their range (observed: the reviser set
    ``basal_rate`` to 0.43-0.49 against a floor of 0.5, 1-2 candidates per
    batch lost to ``validate_params``) and a value outside a parameter's
    options is an error.
    """
    output = output or {}
    legacy = output.get("revised_params")
    if isinstance(legacy, dict) and legacy:
        return dict(legacy), None
    patch = output.get("patch")
    remove = output.get("remove") or []
    if not isinstance(patch, dict):
        return None, "reviser returned no patch"
    if not isinstance(remove, list):
        remove = []
    remove = [str(k) for k in remove]
    if not patch and not remove:
        return None, "reviser returned an empty patch"
    if known_params is not None:
        unknown = [k for k in list(patch) + remove if k not in known_params]
        if unknown:
            return None, f"patch touches unknown parameter(s): {unknown}"
    patch, clamped, cerr = _clamp_to_schema(patch, schema)
    if cerr:
        return None, cerr
    if clamped:
        logger.info("reviser patch clamped into schema range: %s", clamped)
    revised = dict(params)
    for k, v in patch.items():
        if v is None:
            # engine.validate_params coerces any present key (float(None)
            # fails), so "null" can only mean "drop the field".
            revised.pop(k, None)
        else:
            revised[k] = v
    for k in remove:
        revised.pop(k, None)
    if revised == params:
        return None, "patch changed nothing"
    return revised, None
