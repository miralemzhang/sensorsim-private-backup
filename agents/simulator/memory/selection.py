"""Deterministic memory selection for filter / critic / reviser prompts.

Replaces the old "hand the LLM the whole MEMORY.md through a tool call and
truncate it to 16k chars" path. The pipeline now decides in Python which
memory sections a batch needs and injects them verbatim into the prompt.

Vocabulary
----------
* **Schema items** — the enumerable things a memory section can be keyed
  on, derived purely from PARAMETERS.json shape (engine-agnostic):
    - *field names*: every parameter name.
    - *coupling values*: string ``options`` of any parameter,
      ``item_schema.type.options``, ``item_schema._per_type_fields`` keys,
      and ``cohort_paths`` block names.
* **Present items** — the subset of schema items a concrete candidate
  (or a batch of candidates) actually uses. Mirrors step 2 of the critic
  workflow that the LLM used to perform by hand.
* **Section layers** (title-driven, see :func:`classify_title`):
    - ``exact``  — ``Field: <field>`` / ``Coupling: <value>`` naming
      convention, title body equals a schema item.
    - ``token``  — title contains a schema item as a whole token
      (``Coupling: Respiratory Modulation (bi_bc, bi_bf) ...``).
    - ``global`` — ``Global: <topic>`` background knowledge.
    - ``legacy`` — anything else (free-form sections that predate the
      convention; only reachable when the compiled memory is unavailable).

Selection = exact ∪ token sections whose matched items are present, plus
every ``global`` section, plus ``legacy`` sections last — in that
priority order, each layer sorted by title, cut off at ``max_chars``.
Output is byte-deterministic for a given (sections, present items), which
is what makes the block cacheable across the candidates of a batch.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from typing import Any

from agents.simulator.sampling.schema import EngineSchema

FIELD_PREFIX = "Field: "
COUPLING_PREFIX = "Coupling: "
GLOBAL_PREFIX = "Global: "

CONSTRAINT_PREFIX = "Constraint: "

# "curated" = human-reviewed hard constraints (memory/constraints/<engine>.md);
# always injected first and never dropped for budget.
LAYER_ORDER = ("curated", "constraint", "exact", "token", "global", "legacy")

_TOKEN_RE = re.compile(r"[A-Za-z0-9_.]+")
# "<param> is non-null" / "<param> is null (default)" — the cohort_paths
# trigger phrasing used by PARAMETERS.json. Anything else is ignored.
_TRIGGER_RE = re.compile(r"^\s*([A-Za-z0-9_]+)\s+is\s+(non-null|null)\b", re.IGNORECASE)


@dataclass(frozen=True)
class SchemaItems:
    """All enumerable memory keys an engine schema exposes."""

    field_names: frozenset[str]
    coupling_values: frozenset[str]

    def contains(self, token: str) -> bool:
        return token in self.field_names or token in self.coupling_values


@dataclass(frozen=True)
class PresentItems:
    """Schema items used by one candidate (or the union over a batch)."""

    field_names: frozenset[str] = frozenset()
    coupling_values: frozenset[str] = frozenset()

    def contains(self, token: str) -> bool:
        return token in self.field_names or token in self.coupling_values

    def union(self, other: "PresentItems") -> "PresentItems":
        return PresentItems(
            self.field_names | other.field_names,
            self.coupling_values | other.coupling_values,
        )


def schema_items(schema: EngineSchema) -> SchemaItems:
    fields: set[str] = set(schema.parameters.keys())
    values: set[str] = set()
    for spec in schema.parameters.values():
        for o in spec.options or ():
            if isinstance(o, str):
                values.add(o)
        isch = spec.item_schema or {}
        type_spec = isch.get("type")
        if isinstance(type_spec, dict):
            for o in type_spec.get("options") or ():
                if isinstance(o, str):
                    values.add(o)
        per_type = isch.get("_per_type_fields")
        if isinstance(per_type, dict):
            values.update(str(k) for k in per_type.keys())
    for name in _cohort_path_names(schema):
        values.add(name)
    # Boolean gate parameters (e.g. utu `bi_step`, pulse `use_custom_patient`)
    # are two-valued selectors: `Coupling: <param>` is the rules that apply
    # when the gate is ON (present only when the candidate sets it true).
    for name, spec in schema.parameters.items():
        if spec.type == "bool":
            values.add(name)
    return SchemaItems(frozenset(fields), frozenset(values))


def _cohort_path_names(schema: EngineSchema) -> list[str]:
    cp = schema.cohort_paths
    if not isinstance(cp, dict):
        return []
    return [k for k, v in cp.items() if isinstance(v, dict)]


def _active_cohort_paths(schema: EngineSchema, params: Mapping[str, Any]) -> set[str]:
    """Cohort path names whose ``trigger`` ("<param> is [non-]null") holds."""
    active: set[str] = set()
    cp = schema.cohort_paths if isinstance(schema.cohort_paths, dict) else {}
    for name, block in cp.items():
        if not isinstance(block, dict):
            continue
        m = _TRIGGER_RE.match(str(block.get("trigger", "")))
        if not m:
            continue
        pname, cond = m.group(1), m.group(2).lower()
        is_null = params.get(pname) is None
        if (cond == "null" and is_null) or (cond == "non-null" and not is_null):
            active.add(name)
    return active


def enumerate_present_items(schema: EngineSchema, params: Mapping[str, Any]) -> PresentItems:
    """Schema items a candidate exercises (engine-agnostic, by schema shape)."""
    fields: set[str] = set()
    values: set[str] = set()
    for key, value in params.items():
        spec = schema.parameters.get(key)
        if spec is None or value is None:
            continue
        fields.add(key)
        opts = {o for o in (spec.options or ()) if isinstance(o, str)}
        if isinstance(value, bool):
            if value and spec.type == "bool":
                values.add(key)
        elif isinstance(value, str):
            if value in opts:
                values.add(value)
        elif isinstance(value, list):
            for elem in value:
                if isinstance(elem, dict):
                    t = elem.get("type")
                    if isinstance(t, str):
                        values.add(t)
                elif isinstance(elem, str) and elem in opts:
                    values.add(elem)
    values.update(_active_cohort_paths(schema, params))
    return PresentItems(frozenset(fields), frozenset(values))


def union_present_items(items: Iterable[PresentItems]) -> PresentItems:
    out = PresentItems()
    for it in items:
        out = out.union(it)
    return out


def title_tokens(title_body: str) -> list[str]:
    return _TOKEN_RE.findall(title_body)


def classify_title(title: str, items: SchemaItems) -> tuple[str, tuple[str, ...]]:
    """Return ``(layer, matched_keys)`` for a section title.

    ``matched_keys`` are the schema items the title refers to, in title
    order (field names and coupling values mixed). Empty for global/legacy.
    """
    if title.startswith(GLOBAL_PREFIX):
        return "global", ()
    if title.startswith(CONSTRAINT_PREFIX):
        # Cross-parameter constraint written by the primer (executable
        # predicate + evidence). Always relevant: Python enforces it before
        # the LLM stages and the reviser must not re-introduce a violation.
        return "constraint", ()
    body = None
    if title.startswith(FIELD_PREFIX):
        body = title[len(FIELD_PREFIX):]
        if body in items.field_names:
            return "exact", (body,)
    elif title.startswith(COUPLING_PREFIX):
        body = title[len(COUPLING_PREFIX):]
        if body in items.coupling_values:
            return "exact", (body,)
    text = body if body is not None else title
    matched: list[str] = []
    for tok in title_tokens(text):
        if items.contains(tok) and tok not in matched:
            matched.append(tok)
    if matched:
        return "token", tuple(matched)
    return "legacy", ()


@dataclass
class Selection:
    sections: list[tuple[str, str, str]] = field(default_factory=list)  # (title, body, layer)
    dropped_titles: list[str] = field(default_factory=list)
    total_chars: int = 0

    def stats(self) -> dict[str, Any]:
        by_layer: dict[str, int] = {}
        for _, _, layer in self.sections:
            by_layer[layer] = by_layer.get(layer, 0) + 1
        return {
            "sections": len(self.sections),
            "by_layer": by_layer,
            "chars": self.total_chars,
            "dropped_for_budget": len(self.dropped_titles),
        }


def select_sections(
    sections: Mapping[str, str],
    *,
    items: SchemaItems,
    present: PresentItems,
    max_chars: int,
    curated: Mapping[str, str] | None = None,
) -> Selection:
    """Pick and order the memory sections relevant to ``present``.

    A section is relevant when it is ``global``/``legacy``, or when at
    least one of its matched schema items is present. Layers are filled
    in ``LAYER_ORDER``; within a layer sections are taken smallest first
    (ties by title) so that, when the budget binds, as many distinct
    keyed sections as possible make it in and the few oversized ones are
    what gets left out. A section that would push the total past
    ``max_chars`` is dropped (whole, never truncated mid-body) and
    recorded in ``dropped_titles``; the rendered block lists the omitted
    titles so the reader knows they exist. The output is still a pure
    function of (sections, present) — byte-identical across a batch.
    """
    buckets: dict[str, list[tuple[str, str]]] = {layer: [] for layer in LAYER_ORDER}
    for title, body in sections.items():
        layer, matched = classify_title(title, items)
        if layer in ("exact", "token") and not any(present.contains(k) for k in matched):
            continue
        buckets[layer].append((title, body))
    # Curated constraints use the same relevance rule (a Coupling: rule for
    # an absent option is not injected) but are exempt from the budget and
    # rendered under "Constraint: <title>" so the reader knows they are HARD.
    for title, body in (curated or {}).items():
        layer, matched = classify_title(title, items)
        if layer in ("exact", "token") and not any(present.contains(k) for k in matched):
            continue
        buckets["curated"].append((f"{CONSTRAINT_PREFIX}{title}", body))

    sel = Selection()
    budget = max(0, int(max_chars))
    for layer in LAYER_ORDER:
        for title, body in sorted(buckets[layer], key=lambda t: (len(t[1]), t[0])):
            size = len(title) + len(body) + 8  # "## " + newlines
            if layer not in ("curated", "constraint") and sel.total_chars + size > budget:
                sel.dropped_titles.append(title)
                continue
            sel.sections.append((title, body, layer))
            sel.total_chars += size
    return sel


def render_memory_block(selection: Selection) -> str:
    """Byte-deterministic markdown rendering of a selection.

    Sections are rendered in canonical title order (not fill order) so the
    same selected set always renders identically. Omitted titles are
    listed at the end so the model knows a rule exists that it cannot see
    (rather than concluding that memory is silent).
    """
    parts: list[str] = []
    for title, body, _ in sorted(selection.sections, key=lambda t: t[0]):
        parts.append(f"## {title}\n\n{body.strip()}\n")
    if selection.dropped_titles:
        omitted = "\n".join(f"- {t}" for t in sorted(selection.dropped_titles))
        parts.append(
            "## (omitted for space)\n\n"
            "The following memory sections exist but did not fit the budget. "
            "Treat their rules as UNKNOWN (not as absent):\n"
            f"{omitted}\n"
        )
    return "\n".join(parts)


def valid_section_title(title: str, items: SchemaItems) -> str | None:
    """Return None if ``title`` follows the naming convention, else a reason."""
    title = title.strip()
    if title.startswith(FIELD_PREFIX):
        name = title[len(FIELD_PREFIX):].strip()
        if name in items.field_names:
            return None
        return f"'{name}' is not a parameter of this engine"
    if title.startswith(COUPLING_PREFIX):
        val = title[len(COUPLING_PREFIX):].strip()
        if val in items.coupling_values:
            return None
        return f"'{val}' is not a schema option / item type / cohort path of this engine"
    if title.startswith(GLOBAL_PREFIX):
        if title[len(GLOBAL_PREFIX):].strip():
            return None
        return "Global: needs a topic"
    if title.startswith(CONSTRAINT_PREFIX):
        if title[len(CONSTRAINT_PREFIX):].strip():
            return None
        return "Constraint: needs a short name"
    return (
        "title must start with 'Field: <param_name>', 'Coupling: <schema option>', "
        "'Constraint: <short name>' or 'Global: <topic>'"
    )
