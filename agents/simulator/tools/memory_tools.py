"""LLM-callable tools for reading / writing per-engine global memory.

``read_memory(engine_name)`` is given to primer, bank_synth, filter,
critic, reviser, narrator.

``append_memory(section, content, citation?)`` is given ONLY to the primer
(Stage 2) — bank_synth and later stages read but never mutate memory.

``list_memory_sections()`` is a cheap title-only coverage map exposed to
primer + critic so they can do per-engine constraint coverage checks
without paying the token cost of reading the full file.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import logging
import re

from agents.post_processor.agent.tools.base import Tool

from agents.simulator.memory.global_memory import GlobalMemory
from agents.simulator.tools.research_tools import SourceRegistry
from agents.simulator.memory.selection import (
    SchemaItems,
    schema_items,
    valid_section_title,
)

logger = logging.getLogger(__name__)


_SOURCE_RE = re.compile(
    r"(https?://\S+|\bwww\.\S+\.\S+|\bdoi:?\s*10\.\d{4,9}/\S+|\b10\.\d{4,9}/[A-Za-z0-9._;()/:-]{4,}"
    r"|\bPMID:?\s*\d{4,}|\bPMC\d{4,9}\b|\barXiv:?\s*\d{4}\.\d{4,5})",
    re.IGNORECASE,
)


_NUM_RE = re.compile(r"(?<![\d.])(?:\d+(?:\.\d+)?|\.\d+)")


def _num_values(text: str) -> list[tuple[str, float]]:
    out = []
    for m in _NUM_RE.finditer(text or ""):
        try:
            out.append((m.group(0), float(m.group(0))))
        except ValueError:
            continue
    return out


def numbers_not_in_quote(content: str, quote: str) -> list[str]:
    """Numbers stated in ``content`` whose value does not occur in ``quote``
    (compared as values, so 7.0 matches "7" and .5 matches 0.5). Bullet tags
    and the bare 0 / 1 are ignored; everything else must be in the quote."""
    body = re.sub(r"\[(HARD|SOFT)\]", " ", content or "", flags=re.IGNORECASE)
    have = {v for _, v in _num_values(quote)}
    missing: list[str] = []
    for text, v in _num_values(body):
        if v in (0.0, 1.0) and text in ("0", "1"):
            continue
        if v not in have and text not in missing:
            missing.append(text)
    return missing


def has_verifiable_source(citation: str | None) -> bool:
    """True when the citation contains a URL, DOI, PMID or arXiv id."""
    return bool(citation) and bool(_SOURCE_RE.search(citation))


def _load_schema_items(engine_name: str) -> SchemaItems | None:
    """Best-effort schema lookup for title validation (None = skip validation)."""
    try:
        from agents.simulator.sampling.schema import load_engine_schema
        return schema_items(load_engine_schema(engine_name))
    except Exception as exc:  # unknown engine in tests, missing PARAMETERS.json
        logger.debug("append_memory: no schema for %s (%s); title validation off", engine_name, exc)
        return None


class ReadMemoryTool(Tool):
    """Return the full MEMORY.md for an engine (or empty if none yet)."""

    name = "read_memory"
    description = (
        "Read the global domain-knowledge memory for the engine being used. "
        "Returns the full MEMORY.md content as markdown text. "
        "Empty output means no prior knowledge has been stored for this engine."
    )

    def __init__(self, workspace: Path, engine_name: str) -> None:
        self._memory = GlobalMemory(workspace=workspace, engine_name=engine_name)
        self._engine_name = engine_name

    @property
    def parameters(self) -> dict[str, Any]:
        # No parameters — engine is fixed at construction.
        return {"type": "object", "properties": {}, "required": []}

    async def execute(self, **_: Any) -> str:
        text = self._memory.read()
        if not text.strip():
            return f"(MEMORY.md for engine '{self._engine_name}' is empty)"
        return text


class AppendMemoryTool(Tool):
    """Append a fact to a named section of MEMORY.md (primer only).

    Section titles are validated against the engine schema so every new
    section is keyed on a schema item and can be looked up exactly by
    the deterministic memory selection (``Field: <param>``,
    ``Coupling: <option>``) — or is explicitly background
    (``Global: <topic>``). Appending to a section that ALREADY exists
    under a legacy free-form title is still allowed.
    """

    name = "append_memory"
    description = (
        "Append a fact (with optional citation) to a named section of the "
        "engine's MEMORY.md. If the section does not exist, it is created. "
        "Use concise bullet-point content; 1-3 sentences per call. NEW "
        "section titles MUST be 'Field: <param_name>' (a parameter of this "
        "engine), 'Coupling: <option>' (a schema option / item type / cohort "
        "path of this engine) or 'Global: <topic>' (background knowledge not "
        "tied to one parameter). Other titles are rejected and nothing is "
        "written."
    )

    def __init__(
        self,
        workspace: Path,
        engine_name: str,
        *,
        schema_items: SchemaItems | None = None,
        validate_titles: bool = True,
        require_source_citation: bool = False,
        source_registry: "SourceRegistry | None" = None,
        require_hard_numeric: bool = False,
        max_evidence_reuse: int = 2,
    ) -> None:
        self._memory = GlobalMemory(workspace=workspace, engine_name=engine_name)
        self._engine_name = engine_name
        self._validate = validate_titles
        self._items = schema_items
        self._items_loaded = schema_items is not None
        self._require_source = require_source_citation
        # When given, a citation must name an identifier that was retrieved
        # in this run (search result or fetched source) and must not be one
        # of the blocked (engine provenance) sources.
        self._registry = source_registry
        # When set, every appended bullet must be tagged [HARD] and carry a
        # number: an untagged or number-free "rule" is not a constraint.
        self._hard_numeric = require_hard_numeric
        # One evidence quote may back at most this many distinct sections:
        # a table row copied under eight unrelated parameters is not
        # evidence for any of them.
        self._max_evidence_reuse = max(1, int(max_evidence_reuse))
        self._evidence_sections: dict[str, set[str]] = {}
        self.appended: list[dict[str, str]] = []

    @property
    def parameters(self) -> dict[str, Any]:
        return {
            "type": "object",
            "properties": {
                "section": {
                    "type": "string",
                    "description": (
                        "H2 section title (e.g. 'HbA1c ranges', 'COPD severity', "
                        "'Meal carbohydrate ranges'). A new section is created "
                        "if it does not already exist."
                    ),
                },
                "content": {
                    "type": "string",
                    "description": (
                        "Concise markdown content to append. Prefer bullet-point "
                        "facts over prose. Keep to 1-3 sentences per call."
                    ),
                },
                "citation": {
                    "type": "string",
                    "description": (
                        "Source of the fact. When citations are required this MUST name "
                        "an id you retrieved in this run (doi:..., PMID:..., PMCxxxxxxx, "
                        "arXiv:..., or the URL of a fetched page). Appears as a trailing "
                        "<cite:...> marker."
                    ),
                },
                "evidence": {
                    "type": "string",
                    "description": (
                        "VERBATIM sentence(s) (40-400 characters) copied from the cited "
                        "source's abstract or fetched text that state EVERY number in "
                        "`content`. Checked mechanically: a quote that is not found in the "
                        "retrieved text, or that lacks any number the rule states, rejects "
                        "the append."
                    ),
                },
            },
            # Small models drop optional arguments: make the citation (and the
            # evidence quote) schema requirements whenever the tool will
            # reject their absence anyway.
            "required": ["section", "content"]
            + (["citation"] if self._require_source else [])
            + (["evidence"] if self._registry is not None else []),
        }

    def _title_error(self, section: str) -> str | None:
        if not self._validate:
            return None
        if not self._items_loaded:
            self._items = _load_schema_items(self._engine_name)
            self._items_loaded = True
        if self._items is None:
            return None
        if section.strip() in self._memory.sections():
            return None  # legacy section already on disk — extending it is fine
        reason = valid_section_title(section, self._items)
        if reason is None:
            return None
        options = sorted(self._items.coupling_values)
        return (
            f"Error: section title {section!r} rejected ({reason}). Nothing was "
            f"written. Use 'Field: <param_name>' with a parameter of this engine, "
            f"'Coupling: <option>' with one of {options}, or 'Global: <topic>' "
            f"for background knowledge. Retry append_memory with a valid title."
        )

    async def execute(
        self, section: str, content: str, citation: str | None = None,
        evidence: str | None = None, **_: Any
    ) -> str:
        err = self._title_error(section)
        if err is not None:
            return err
        if self._require_source and not has_verifiable_source(citation):
            return (
                "Error: append_memory requires a verifiable citation (a URL, a DOI such as "
                "10.xxxx/..., or a PMID/PMCID/arXiv id) in the `citation` field; got "
                f"{citation!r}. Nothing was written. Cite the source you retrieved or skip the fact."
            )
        if self._registry is not None:
            ok, detail = self._registry.check_citation(citation)
            if not ok:
                return f"Error: citation rejected — {detail}. Nothing was written."
            canonical, detail = self._registry.resolve_evidence(citation, evidence)
            if canonical is None:
                return (
                    f"Error: evidence rejected — {detail}. Copy a sentence verbatim from the "
                    f"abstract / fetched text of {citation!r} that states the numbers, or do "
                    f"not write this rule. Nothing was written."
                )
            evidence = canonical
            ev_norm = " ".join((evidence or "").split()).lower()
            missing = numbers_not_in_quote(content, evidence or "")
            if missing:
                return (
                    f"Error: the numbers {missing} in `content` do not occur in the evidence quote. "
                    "EVERY number in a rule must be stated in the quoted source text: no worked "
                    "examples, no unit conversions, no engine-schema ranges. Quote the sentence / "
                    "table row that states all of them (fetch_source with focus=[...]), or write "
                    "only the numbers the quote states. Nothing was written."
                )
            ev_key = ev_norm[:200]
            users = self._evidence_sections.setdefault(ev_key, set())
            if section not in users and len(users) >= self._max_evidence_reuse:
                return (
                    f"Error: this exact evidence quote already backs {sorted(users)}; one passage "
                    f"cannot be the evidence for more than {self._max_evidence_reuse} sections. "
                    f"Quote the passage that states THIS rule's numbers (fetch_source with focus=[...]), "
                    f"or do not write it. Nothing was written."
                )
            users.add(section)
        if self._hard_numeric:
            bullets = [l.strip() for l in content.splitlines() if l.strip().startswith(("-", "*", "•"))]
            if not bullets:
                return ("Error: content must be one or more '- [HARD] ...' bullets. Nothing was written.")
            bad = [b for b in bullets if "[HARD]" not in b or not re.search(r"\d", b)]
            if bad:
                return (
                    "Error: every bullet must start with '[HARD]' and state a number with a unit "
                    f"(a rule without a value is not a constraint). Offending: {bad[0][:120]!r}. "
                    "Nothing was written."
                )
        cite = citation
        if evidence and self._registry is not None:
            ev = " ".join(evidence.split())[:400].replace("<", "‹").replace(">", "›")
            cite = f"{citation} | evidence: \"{ev}\""
        self._memory.append(section=section, content=content, citation=cite)
        self.appended.append({"section": section, "citation": citation or "", "evidence": (evidence or "")[:400]})
        return f"Appended {len(content)} chars to memory::{self._engine_name}::{section}"


class ListMemorySectionsTool(Tool):
    """Return only the H2 section titles in MEMORY.md (title-only coverage map).

    Cheaper than ``read_memory`` — primer / critic call this first to decide
    whether a coupling section already exists for a given schema item before
    deciding to fetch the full file or web-search.
    """

    name = "list_memory_sections"
    description = (
        "List the H2 section titles in the engine's MEMORY.md, with each "
        "section's body length. Cheap coverage map (no body content). Use "
        "BEFORE `read_memory` to decide whether a Coupling/Field section "
        "already covers a given schema item."
    )

    def __init__(self, workspace: Path, engine_name: str) -> None:
        self._memory = GlobalMemory(workspace=workspace, engine_name=engine_name)
        self._engine_name = engine_name

    @property
    def parameters(self) -> dict[str, Any]:
        return {"type": "object", "properties": {}, "required": []}

    async def execute(self, **_: Any) -> str:
        sections = self._memory.sections()
        entries = [
            {
                "title": title,
                "body_chars": len(body),
                "has_citation": "<cite:" in body,
            }
            for title, body in sections.items()
        ]
        return json.dumps(entries, ensure_ascii=False)


class AppendConstraintTool(Tool):
    """Primer-only: write a cross-parameter constraint with an executable
    predicate, its derivation and verbatim evidence (see
    :mod:`agents.simulator.memory.predicates`).

    Mechanical checks, all of which reject the write:
    * the title is ``Constraint: <short name>``;
    * the citation names a source retrieved this run and the ``evidence``
      quote occurs verbatim in that source's retrieved text;
    * the predicate parses, uses only this engine's parameter names, and is
      neither always true nor always false on samples from the schema box;
    * every number in the predicate is stated in the evidence or in the
      derivation (0, 1, 2, 100 excepted), and every number in ``statement``
      is stated in the evidence, the derivation or the predicate;
    * one evidence quote backs at most ``max_evidence_reuse`` constraints.
    """

    name = "append_constraint"
    description = (
        "Write ONE cross-parameter physiological constraint to memory as an executable "
        "predicate. `constraint` is a Python-style boolean expression over EXACT schema "
        "parameter names in SCHEMA units (e.g. `basal_rate * 24 <= 1.2 * total_daily_basal`, "
        "`2.5 <= correction_bolus / carb_insulin_ratio <= 4.5`, `running_duration[1] == 0 or "
        "running_speed <= 4.0`, `custom_B_overrides['R_ELBOW__R_WRIST'][0] > 0.15`); allowed: "
        "+ - * / ** comparisons (chained ok) and/or/not, abs/min/max/sqrt/log/exp, indexing "
        "with a constant int (arrays) or a constant quoted key (dict-valued parameters), "
        "== / in for options. It must "
        "involve at least two parameters (or one parameter and a scenario option) and must be "
        "violable within the schema ranges. `derivation` states how the quoted numbers and "
        "units map onto the schema parameters (unit conversions, slack). `evidence` is a "
        "verbatim quote from the cited source. Rejected writes return the reason."
    )

    def __init__(
        self,
        workspace: Path,
        engine_name: str,
        *,
        source_registry: "SourceRegistry | None" = None,
        schema=None,
        max_evidence_reuse: int = 2,
        box_samples: int = 2000,
        user_query: str = "",
    ) -> None:
        self._memory = GlobalMemory(workspace=workspace, engine_name=engine_name)
        self._engine_name = engine_name
        self._registry = source_registry
        self._schema = schema
        # Scenario constraints: citation "query", evidence copied verbatim
        # from the user's query, stored per query fingerprint.
        self._user_query = " ".join((user_query or "").split())
        self._query_file = self._memory.query_constraints_file(self._user_query) if self._user_query else None
        if self._schema is None:
            try:
                from agents.simulator.sampling.schema import load_engine_schema
                self._schema = load_engine_schema(engine_name)
            except Exception as exc:
                logger.debug("append_constraint: no schema for %s (%s)", engine_name, exc)
        self._max_evidence_reuse = max(1, int(max_evidence_reuse))
        self._box_samples = box_samples
        self._evidence_sections: dict[str, set[str]] = {}
        self.appended: list[dict[str, str]] = []
        self.rejected: list[dict[str, str]] = []

    @property
    def parameters(self) -> dict[str, Any]:
        return {
            "type": "object",
            "properties": {
                "section": {"type": "string", "description": "'Constraint: <short name>' (e.g. 'Constraint: basal rate vs total daily basal')."},
                "statement": {"type": "string", "description": "One sentence, human-readable, stating the rule (numbers must come from evidence / derivation / predicate)."},
                "constraint": {"type": "string", "description": "Executable predicate over schema parameter names in schema units."},
                "derivation": {"type": "string", "description": "How the quoted numbers + units become the predicate (conversions, slack, which schema parameter is which quantity)."},
                "citation": {"type": "string", "description": "A source id / URL retrieved in this run (doi:..., PMID:..., PMCxxxxxx, arXiv:..., URL) — or the word 'query' for a requirement the user's scenario query itself states."},
                "evidence": {"type": "string", "description": "VERBATIM sentence(s) (40-400 chars) from the cited source stating the numbers the derivation uses; with citation 'query', the phrase copied verbatim from the user's query."},
                "tag": {"type": "string", "enum": ["HARD", "SOFT"], "description": "HARD = violating it is physiologically impossible / contradictory (Python enforces it); SOFT = advisory only."},
            },
            "required": ["section", "statement", "constraint", "derivation", "citation", "evidence"],
        }

    async def execute(self, section: str, statement: str, constraint: str, derivation: str,
                      citation: str | None = None, evidence: str | None = None, tag: str = "HARD", **_: Any) -> str:
        from agents.simulator.memory.predicates import (
            PredicateError, compile_predicate, triviality_error, unexplained_numbers,
            unexplained_statement_numbers,
        )
        section = (section or "").strip()
        if not section.startswith("Constraint: ") or not section[len("Constraint: "):].strip():
            return self._reject(section, constraint, "section must be 'Constraint: <short name>'")
        tag = (tag or "HARD").upper()
        if tag not in ("HARD", "SOFT"):
            return self._reject(section, constraint, "tag must be HARD or SOFT")
        is_query = (citation or "").strip().lower() == "query"
        if is_query:
            citation = "query"
            if not self._user_query or self._query_file is None:
                return self._reject(section, constraint, "citation 'query' is not available: this run has no scenario query")
            if not evidence or not quote_in_query(evidence, self._user_query):
                return self._reject(section, constraint,
                                    "evidence rejected — with citation 'query' the evidence must be a phrase copied "
                                    "VERBATIM from the user's scenario query")
        else:
            if not has_verifiable_source(citation):
                return self._reject(section, constraint, "citation must be a URL / DOI / PMID / PMCID / arXiv id you retrieved (or 'query' for a requirement the scenario query states)")
            if self._registry is not None:
                ok, detail = self._registry.check_citation(citation)
                if not ok:
                    return self._reject(section, constraint, f"citation rejected — {detail}")
                canonical, detail = self._registry.resolve_evidence(citation, evidence)
                if canonical is None:
                    return self._reject(section, constraint, f"evidence rejected — {detail}; copy a sentence verbatim from the fetched text")
                evidence = canonical
        known = set(self._schema.parameters) if self._schema is not None else None
        try:
            pred = compile_predicate(constraint, known_params=known)
        except PredicateError as exc:
            return self._reject(section, constraint, f"constraint expression rejected — {exc}")
        # A scenario requirement may narrow ONE parameter (the schema range is
        # the engine's; the query's is narrower); literature constraints may not.
        if not is_query and len(pred.params) < 2 and not any(isinstance(c, str) for c in _string_constants(constraint)):
            return self._reject(section, constraint,
                                "a constraint must relate at least two schema parameters (or one parameter and a "
                                "scenario option); single-parameter ranges are already enforced by the schema")
        if self._schema is not None:
            err = triviality_error(pred, self._schema, n=self._box_samples)
            if err:
                return self._reject(section, constraint, f"constraint rejected — {err}")
        missing = unexplained_numbers(constraint, evidence=evidence or "", derivation=derivation or "")
        if missing:
            return self._reject(section, constraint,
                                f"the numbers {missing} in the predicate are stated neither in the evidence quote nor "
                                f"in the derivation; state every conversion factor / slack explicitly in `derivation` "
                                f"or take the value from the quote")
        stmt_nums = unexplained_statement_numbers(statement, sources=[evidence or "", derivation or "", constraint])
        if stmt_nums:
            return self._reject(section, constraint,
                                f"the numbers {sorted(stmt_nums)} in `statement` come from nowhere (not in evidence, "
                                f"derivation or predicate)")
        ev_norm = " ".join((evidence or "").split()).lower()[:200]
        users = self._evidence_sections.setdefault(ev_norm, set())
        if section not in users and len(users) >= self._max_evidence_reuse:
            return self._reject(section, constraint, f"this evidence quote already backs {sorted(users)}; one passage "
                                f"cannot back more than {self._max_evidence_reuse} constraints")
        users.add(section)
        stmt = " ".join((statement or "").split())
        expr = pred.expr
        deriv = " ".join((derivation or "").split())
        content = f"- [{tag}] {stmt}\n  constraint: {expr}\n  derivation: {deriv}"
        ev = " ".join((evidence or "").split())[:400].replace("<", "‹").replace(">", "›")
        cite = f"{citation} | evidence: \"{ev}\""
        if is_query:
            self._memory.append_to(self._query_file, section, content, cite)
            self.appended.append({"section": section, "constraint": expr, "citation": "query", "evidence": ev, "tag": tag})
            return f"Appended scenario constraint (this query only) to {self._query_file.name}::{section}: {expr}"
        self._memory.append(section=section, content=content, citation=cite)
        self.appended.append({"section": section, "constraint": expr, "citation": citation or "", "evidence": ev, "tag": tag})
        return f"Appended constraint to memory::{self._engine_name}::{section}: {expr}"

    def _reject(self, section: str, constraint: str, reason: str) -> str:
        self.rejected.append({"section": section, "constraint": constraint or "", "reason": reason})
        return f"Error: {reason}. Nothing was written."


def quote_in_query(quote: str, user_query: str) -> bool:
    """``quote`` occurs verbatim (whitespace / case / typographic punctuation
    folded) in the user's scenario query and is at least 8 characters."""
    from agents.simulator.tools.research_tools import normalize_quote_text
    q = normalize_quote_text(quote)
    return len(q) >= 8 and q in normalize_quote_text(user_query)


def _string_constants(expr: str) -> list[str]:
    import ast
    try:
        tree = ast.parse(expr or "", mode="eval")
    except SyntaxError:
        return []
    return [n.value for n in ast.walk(tree) if isinstance(n, ast.Constant) and isinstance(n.value, str)]
