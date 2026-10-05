"""Verify that a rejection cites a rule that really exists.

Filter REJECTs and critic REVISE/FAILs must quote the rule they rely on.
The quote is looked up in what the model was actually shown:

* the ENGINE SCHEMA block  -> ``"schema"``; but a quote of one of the
  schema's *mechanically enforced* lines (``Range:``, ``Options:``,
  ``Conflicts with:``, ``Active when:``) -> ``"schema_enforced"``: every
  candidate the LLM sees has already passed ``engine.validate_params`` /
  the sampler's gate handling, so a rejection built on such a line is
  wrong by construction (observed: "StochasticOpenLoop is not a valid
  option" while quoting the Options line that lists it).
* a ``[HARD]`` memory bullet that carries an executable ``constraint:``
  line -> ``"enforced"``: Python already evaluated that predicate on every
  candidate (Stage 5 and after each reviser patch), so an LLM rejection
  quoting it can only be a misreading (observed: "0.184 mV below the
  0.1-0.8 mV minimum", 11 times out of 11)
* a ``[SOFT]`` memory bullet with a ``constraint:`` line -> ``"advisory"``:
  Python evaluates it too and hands violations to the reviser before the
  critic runs (finalize), so it is neither grounds for a filter REJECT
  (observed: 11 of 90 candidates rejected on a 30-50% basal-share norm
  that a one-field patch fixes) nor for a critic REVISE / FAIL
* a memory bullet tagged ``[HARD]`` or any bullet under a
  ``Constraint:`` section -> ``"hard"``
* any other memory bullet -> ``"soft"``
* nowhere -> ``"not_found"``

The filter may reject on ``schema`` / ``hard`` / ``soft`` (SOFT rules keep
some force, per product decision) but never on ``not_found``; the critic
may REVISE/FAIL only on ``schema`` / ``hard``. Anything else is downgraded
to PASS and recorded, which removes the hallucinated "value X violates range
[a, b]" rejections observed on mgipsim without adding any domain code.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

_WS = re.compile(r"\s+")
MIN_QUOTE_CHARS = 12


def _norm(text: str) -> str:
    return _WS.sub(" ", (text or "")).strip().lower()


_ENFORCED_PREFIXES = ("range:", "options:", "conflicts with:", "active when:")


@dataclass(frozen=True)
class RuleIndex:
    """Pre-normalized views of the schema block and the memory block."""

    schema: str
    hard_bullets: tuple[str, ...]
    soft_bullets: tuple[str, ...]
    enforced_lines: tuple[str, ...] = ()
    enforced_bullets: tuple[str, ...] = ()
    advisory_bullets: tuple[str, ...] = ()

    @classmethod
    def build(cls, *, schema_block: str, memory_block: str) -> "RuleIndex":
        hard: list[str] = []
        soft: list[str] = []
        enforced = tuple(
            _norm(line) for line in (schema_block or "").splitlines()
            if _norm(line).startswith(_ENFORCED_PREFIXES)
        )
        enforced_bullets: list[str] = []
        advisory_bullets: list[str] = []
        in_constraint = False
        last: str | None = None
        last_list: list[str] | None = None
        for line in (memory_block or "").splitlines():
            stripped = line.strip()
            if stripped.startswith("## "):
                in_constraint = stripped[3:].startswith("Constraint:")
                last = None
                continue
            if stripped.lower().startswith("constraint:") and last is not None and last_list is not None:
                target = enforced_bullets if last_list is hard else advisory_bullets
                if last in last_list:
                    last_list.remove(last)
                target.append(last)
                target.append(_norm(stripped))
                continue
            if not stripped.startswith(("-", "*", "•")):
                continue
            body = _norm(stripped.lstrip("-*• "))
            explicit_soft = body.startswith("[soft]") or body.startswith("**[soft]**")
            if (in_constraint and not explicit_soft) or body.startswith("[hard]") or body.startswith("**[hard]**"):
                hard.append(body); last_list = hard
            else:
                soft.append(body); last_list = soft
            last = body
        return cls(schema=_norm(schema_block), hard_bullets=tuple(hard), soft_bullets=tuple(soft),
                   enforced_lines=enforced, enforced_bullets=tuple(enforced_bullets),
                   advisory_bullets=tuple(advisory_bullets))

    def classify(self, quote: str | None) -> str:
        q = _norm(quote or "")
        if len(q) < MIN_QUOTE_CHARS:
            return "not_found"
        # Drop the tag if the model quoted it; match on the rule text.
        q_body = re.sub(r"^\**\[(hard|soft)\]\**\s*", "", q)
        q_expr = re.sub(r"^constraint:\s*", "", q_body)
        for b in self.enforced_bullets:
            if q_body in b or b in q_body or (b.startswith("constraint:") and q_expr and q_expr in b):
                return "enforced"
        for b in self.advisory_bullets:
            if q_body in b or b in q_body or (b.startswith("constraint:") and q_expr and q_expr in b):
                return "advisory"
        for b in self.hard_bullets:
            if q_body in b:
                return "hard"
        for b in self.soft_bullets:
            if q_body in b:
                return "soft"
        if q_body in self.schema:
            for line in self.enforced_lines:
                if q_body in line or line in q_body:
                    return "schema_enforced"
            return "schema"
        # Tolerate a quote spanning tag + text with minor spacing differences.
        for b in self.hard_bullets:
            if q in b:
                return "hard"
        return "not_found"


FILTER_MAY_REJECT_ON = frozenset({"schema", "hard", "soft"})
CRITIC_MAY_FAIL_ON = frozenset({"schema", "hard"})
