"""Memory consolidator sub-agent (runs inside ``prime``, once per job).

Input: a *group* of raw MEMORY.md sections that all concern the same
schema item (``Field: <param>`` / ``Coupling: <option>``), or a chunk of
free-form / ``Global:`` sections. Output: a small set of clean, merged
sections whose titles follow the naming convention so that
:mod:`agents.simulator.memory.selection` can look them up exactly.

The raw MEMORY.md is never modified — it stays the append-only log that
the primer writes to. The consolidated text goes to ``MEMORY.compiled.md``
(see :mod:`agents.simulator.memory.compiled`).
"""

from __future__ import annotations

import json
from typing import Any

from agents.post_processor.agent.tools.registry import ToolRegistry

from agents.simulator.deps import AgentDeps
from agents.simulator.sub_agents.base import CommitTool, SubAgentBase


_SYSTEM_PROMPT = """\
You are the **memory consolidator** for a physiological / sensor simulation
system. An append-only knowledge file has accumulated many overlapping
sections written by different runs. You receive ONE group of raw sections
and must rewrite it as a small set of clean sections.

Rule strength tags (MANDATORY on every bullet)
----------------------------------------------
Some bullets carry indented continuation lines `constraint: <expr>` and
`derivation: <text>` (executable cross-parameter predicates). Copy BOTH
lines VERBATIM, indented by two spaces, directly under the bullet they
belong to; never rewrite, merge or drop the expression, and never move it
under a different bullet.

Prefix EVERY bullet with `[HARD]` or `[SOFT]`:
- `[HARD]` — violating it is physically / physiologically IMPOSSIBLE or
  the engine cannot run it (e.g. "a beat interval below 0.25 s cannot
  occur", "artifact amplitude must be in [0, 1] a.u."). A HARD rule
  needs a citation that names a verifiable source (URL / DOI / standard).
  If in doubt, it is SOFT.
- `[SOFT]` — anything else: typical or recommended values, "should" /
  "prefer" / "avoid" advice, batch diversity or stratification strategy,
  scenario-specific pairings ("walking noise implies exercise heart
  rate"). SOFT rules are advisory to the critic and never cause a
  rejection.
- Worked examples: "normal resting heart rate is 60–100 bpm" → SOFT (a
  norm, not a limit; 45 bpm exists). "a 30-second recording cannot
  contain a 45-second event" → HARD. "TDD/body_weight above 3 U/kg/day
  does not occur in T1D adults" with a source → HARD. "resting HR above
  90 bpm is associated with mortality" → not a rule at all: drop it.
- Drop bullets that merely restate the engine schema (its ranges,
  options, dependencies): the engine already enforces them and they only
  dilute the memory. Keep a schema range only when the bullet adds a
  physiological reason that narrows it.

What to preserve (non-negotiable)
---------------------------------
- EVERY quantitative rule: ranges, thresholds, units, and the condition
  under which each applies. Merge duplicates and near-duplicates into a
  single statement. NEVER invent a value; NEVER widen or narrow a range;
  if two sources disagree, keep both with their conditions.
- Rules written for a specific past scenario (e.g. "for the sleep
  scenario, walking noise must not be selected") are KEPT but rewritten
  as explicit conditionals: "If the scenario involves sleep, then ...".
  Never drop them and never state them unconditionally.

Titles (validated by the pipeline — anything else is rejected)
--------------------------------------------------------------
- `Field: <param_name>` — rules whose subject is one parameter.
  <param_name> MUST be one of ALLOWED PARAMETERS in the user prompt.
- `Coupling: <option>` — rules conditioned on a categorical option,
  preset, model or cohort path. <option> MUST be one of ALLOWED OPTIONS.
- `Global: <topic>` — ONLY genuine background facts that are not tied to
  a specific parameter or option. Keep these short.
When an input section is a "strategy" or background text whose bullets
are really per-parameter rules, split those bullets into the matching
`Field:` / `Coupling:` sections and keep only true background as
`Global:`. If the group has a TARGET TITLE, emit that title (you may add
further sections for rules that clearly belong to another parameter or
option).

Output format (the `markdown` field of `commit_consolidated`)
------------------------------------------------------------
One markdown document, one H2 heading per section, exactly like:

    ## Field: bi_mu

    - rule ...
    - rule ...
    Sources: <cite:...>, <cite:...>

    ## Global: <topic>

    - fact ...

- Bodies are markdown bullet lists only, every bullet starting with
  `- [HARD] ` or `- [SOFT] `. No H1/H3 headings, no preambles, no meta
  commentary ("this section merges...").
- End each body with exactly one line `Sources: ...` listing the
  distinct `<cite:...>` values seen in the inputs (deduplicated). Omit
  the line if there were no citations.
- Do not repeat the title inside the body. Do NOT wrap the document in
  code fences and do NOT emit JSON — plain markdown text only.

Finish by calling `commit_consolidated` with the whole document in
`markdown`.
"""


# A single markdown string instead of a nested array of objects: with
# nested JSON the model stringified the array (sometimes double-wrapped)
# and left raw newlines / quotes inside, which no JSON parser accepts.
# Markdown with "## <title>" headings is exactly MEMORY.md's format and is
# split by the same parser.
_COMMIT_SCHEMA = {
    "type": "object",
    "properties": {
        "markdown": {
            "type": "string",
            "description": (
                "Consolidated sections as ONE markdown document: '## Field: <param_name>' | "
                "'## Coupling: <option>' | '## Global: <topic>' headings, each followed by a "
                "bullet-list body. Plain text, no code fences, no JSON."
            ),
        },
    },
    "required": ["markdown"],
}


class ConsolidatorAgent(SubAgentBase):
    name = "consolidator"
    force_commit = True

    def __init__(
        self,
        deps: AgentDeps,
        *,
        engine_name: str,
        target_title: str | None,
        sources: list[tuple[str, str]],
        allowed_fields: list[str],
        allowed_options: list[str],
    ) -> None:
        super().__init__(deps)
        self._engine_name = engine_name
        self._target_title = target_title
        self._sources = sources
        self._allowed_fields = allowed_fields
        self._allowed_options = allowed_options

    def build_system_prompt(self) -> str:
        return _SYSTEM_PROMPT

    def build_user_prompt(self) -> str:
        raw = "\n\n".join(f"### RAW SECTION: {t}\n{b.strip()}" for t, b in self._sources)
        target = self._target_title or "(none — free-form / background group)"
        return (
            f"Engine: {self._engine_name}\n"
            f"TARGET TITLE: {target}\n\n"
            f"ALLOWED PARAMETERS (for 'Field: <param_name>'):\n"
            f"{json.dumps(self._allowed_fields)}\n\n"
            f"ALLOWED OPTIONS (for 'Coupling: <option>'):\n"
            f"{json.dumps(self._allowed_options)}\n\n"
            f"RAW SECTIONS ({len(self._sources)}):\n\n{raw}\n\n"
            f"Consolidate and call `commit_consolidated` with the markdown document."
        )

    def build_tools(self):
        registry = ToolRegistry()
        commit = CommitTool(
            name="commit_consolidated",
            description="Terminal tool: submit the consolidated sections.",
            schema=_COMMIT_SCHEMA,
        )
        registry.register(commit)
        return registry, commit


def parse_sections_payload(payload: dict[str, Any] | None) -> list[tuple[str, str]]:
    """Normalize the commit payload into ``[(title, body)]`` (no validation).

    Accepts the ``markdown`` document (current schema) and, for backward
    compatibility, a ``sections`` list of ``{title, body}`` dicts.
    """
    from agents.simulator.memory.global_memory import parse_sections

    out: list[tuple[str, str]] = []
    payload = payload or {}
    md = payload.get("markdown")
    if isinstance(md, str) and md.strip():
        text = md.strip()
        if text.startswith("```"):
            text = text.strip("`")
            if text.lower().startswith("markdown"):
                text = text[len("markdown"):]
        # parse_sections drops a leading H1; make sure the doc starts at an H2.
        if not text.lstrip().startswith("#"):
            text = "## " + text.lstrip() if text.lstrip().startswith(("Field:", "Coupling:", "Global:")) else text
        for title, body in parse_sections("# doc\n\n" + text).items():
            title, body = title.strip(), body.strip()
            if title and body:
                out.append((title, body))
        return out
    for entry in payload.get("sections") or []:
        if not isinstance(entry, dict):
            continue
        title = str(entry.get("title", "")).strip()
        body = str(entry.get("body", "")).strip()
        if title and body:
            out.append((title, body))
    return out
