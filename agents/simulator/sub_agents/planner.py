"""Constraint planner (runs before the primer in ``prime``).

Reads the user query and the full engine schema (parameter names, units,
descriptions, hints, dependencies, cohort paths) and — WITHOUT searching —
lists the cross-parameter physiological constraints worth researching:
which schema parameters they tie together, the physiological question to
answer, the expected form of the predicate, and a query priority. Python
then validates every plan (parameter names must exist, at least two
parameters or one parameter plus a scenario option), caps the list, and
hands it to the primer as its research agenda.

Single-parameter ranges are explicitly out of scope: the engine schema
already enforces them.
"""

from __future__ import annotations

from typing import Any

from agents.post_processor.agent.tools.registry import ToolRegistry

from agents.simulator.deps import AgentDeps
from agents.simulator.sub_agents.base import CommitTool, SubAgentBase
from agents.simulator.tools.engine_tools import format_engine_schema

_SYSTEM_PROMPT = """\
You are the **constraint planner** for a physiological / sensor simulation
system. A batch sampler draws parameter combinations for a simulation
engine; the engine schema already enforces each parameter's own range and
options. What the schema CANNOT express is whether a COMBINATION of values
is physiologically consistent — and that is what you plan to research.

Your input: the user's scenario query and the engine's full parameter
schema (names, units, descriptions, hints, dependencies, cohort paths).

Your output: a list of candidate cross-parameter constraints to research,
each with
- `name`: short, unique;
- `params`: the EXACT schema parameter names involved (2 or more; or 1
  parameter plus a scenario option named in `condition`);
- `condition` (optional): a scenario option / gate under which the
  constraint applies (e.g. "controller_name == 'SAPT'");
- `question`: the physiological question whose answer gives the numbers
  (with the units of the schema parameters);
- `expected_form`: the shape of the predicate you expect, e.g.
  "basal_rate * 24 <= k * total_daily_basal" — a sketch, not a result;
- `priority`: high / medium / low by relevance to the user query and by how
  often random sampling within the schema ranges would violate it;
- `rationale`: one sentence;
- `source`: "literature" (default: the primer researches it) or "query"
  for a requirement the user's query ITSELF states — the population, an
  event that must / must not happen, a setting the scenario fixes. The
  primer writes those without research, quoting the query; they may
  involve a single parameter. List them FIRST, with `question` = the
  query phrase they come from.

Rules
- Read every parameter's description, unit and hint: a parameter named
  like a physical quantity may be a normalized coefficient (then physiology
  in physical units does NOT apply to it — say so and skip it).
- Do NOT plan single-parameter ranges, restatements of schema
  dependencies (`conflicts_with`, `ignored_when`, cohort paths) or engine
  mechanics; plan physiology / physics that links parameters: conservation
  (per-hour x 24 = per-day), ratios (ISF vs ICR), ordering (diastolic <
  systolic; T-wave < R-wave amplitude), co-variation (heart rate vs
  respiratory rate), scenario consistency (exercise settings vs the
  subject's fitness / condition), dose-per-body-mass.
- Prefer constraints random sampling would actually violate: check the
  ranges — if the ranges make a violation impossible, skip it.
- 6 to 12 plans, most relevant first. Call `commit_plan` once.
"""

_COMMIT_SCHEMA = {
    "type": "object",
    "properties": {
        "plans": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "name": {"type": "string"},
                    "params": {"type": "array", "items": {"type": "string"}},
                    "condition": {"type": "string"},
                    "question": {"type": "string"},
                    "expected_form": {"type": "string"},
                    "priority": {"type": "string", "enum": ["high", "medium", "low"]},
                    "rationale": {"type": "string"},
                    "source": {"type": "string", "enum": ["literature", "query"]},
                },
                "required": ["name", "params", "question", "expected_form", "priority"],
            },
        },
        "skipped": {
            "type": "array",
            "items": {"type": "string"},
            "description": "Parameters / ideas deliberately not planned and why (e.g. normalized coefficients).",
        },
    },
    "required": ["plans"],
}

_PRIORITY_RANK = {"high": 0, "medium": 1, "low": 2}


def validate_plans(plans: list[dict[str, Any]], known_params: set[str], *, max_plans: int) -> tuple[list[dict[str, Any]], list[dict[str, str]]]:
    """Keep well-formed plans (existing parameter names, >= 2 params or 1 +
    condition), de-duplicated by name, sorted by priority, capped."""
    kept: list[dict[str, Any]] = []
    rejected: list[dict[str, str]] = []
    seen: set[str] = set()
    for p in plans or []:
        if not isinstance(p, dict):
            continue
        name = str(p.get("name") or "").strip()
        params = [str(x).strip() for x in (p.get("params") or []) if str(x).strip()]
        params = list(dict.fromkeys(params))
        unknown = [x for x in params if x not in known_params]
        if not name or name.lower() in seen:
            rejected.append({"name": name, "reason": "missing or duplicate name"})
            continue
        if unknown:
            rejected.append({"name": name, "reason": f"unknown parameter(s) {unknown}"})
            continue
        source = "query" if str(p.get("source") or "").lower() == "query" else "literature"
        if source != "query" and len(params) < 2 and not str(p.get("condition") or "").strip():
            rejected.append({"name": name, "reason": "fewer than two parameters and no condition"})
            continue
        if not params:
            rejected.append({"name": name, "reason": "no parameters"})
            continue
        seen.add(name.lower())
        kept.append({
            "name": name, "params": params, "condition": str(p.get("condition") or "").strip(),
            "question": str(p.get("question") or "").strip(), "expected_form": str(p.get("expected_form") or "").strip(),
            "priority": str(p.get("priority") or "medium").lower() if str(p.get("priority") or "").lower() in _PRIORITY_RANK else "medium",
            "rationale": str(p.get("rationale") or "").strip(),
            "source": source,
        })
    # Scenario requirements first (no research needed), then by priority.
    kept.sort(key=lambda p: (0 if p["source"] == "query" else 1, _PRIORITY_RANK[p["priority"]]))
    return kept[: max(1, int(max_plans))], rejected


def render_plan(plans: list[dict[str, Any]]) -> str:
    lines = []
    for i, p in enumerate(plans, 1):
        cond = f" [when {p['condition']}]" if p.get("condition") else ""
        src = " [SCENARIO: stated by the query — write it with citation \"query\", no research]" if p.get("source") == "query" else ""
        lines.append(f"{i}. {p['name']} ({p['priority']}){src} — params: {', '.join(p['params'])}{cond}\n"
                     f"   question: {p['question']}\n"
                     f"   expected form: {p['expected_form']}")
    return "\n".join(lines)


class ConstraintPlannerAgent(SubAgentBase):
    name = "planner"
    force_commit = True

    def __init__(self, deps: AgentDeps, *, engine_name: str, user_query: str) -> None:
        super().__init__(deps)
        self._engine_name = engine_name
        self._user_query = user_query

    def build_system_prompt(self) -> str:
        return _SYSTEM_PROMPT

    def build_user_prompt(self) -> str:
        return (
            f"Engine: {self._engine_name}\n"
            f"User scenario query: {self._user_query!r}\n\n"
            f"ENGINE SCHEMA:\n{format_engine_schema(self._engine_name)}\n\n"
            f"Call `commit_plan` with the constraints to research."
        )

    def build_tools(self):
        registry = ToolRegistry()
        commit = CommitTool(name="commit_plan", description="Terminal tool: submit the research plan.", schema=_COMMIT_SCHEMA)
        registry.register(commit)
        return registry, commit
