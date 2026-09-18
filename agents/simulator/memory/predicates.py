"""Executable cross-parameter constraints ("predicates") in memory.

Why
---
Single-parameter ranges are already enforced by the engine schema, so a
memory rule only helps the batch when it ties SEVERAL schema parameters
together (basal rate x 24 h vs. total daily basal; correction factor vs.
carb ratio via the 1800 / 500 rules; T-wave vs. R-wave amplitude). Such a
rule is only useful if it can be *applied* reliably — and an LLM applying
"0.1-0.8 mV" to a value of 0.184 got it wrong 11 times out of 11. So a
constraint carries, next to its prose and its verbatim evidence, an
executable predicate over schema parameter names in schema units, and
Python evaluates it deterministically at Stage 5 (prune_local) and after
every reviser patch.

Memory layout (one bullet, continuation lines indented by two spaces)::

    ## Constraint: basal rate vs total daily basal
    - [HARD] The hourly basal rate summed over the day cannot exceed the
      stated total daily basal by more than 20%.
      constraint: basal_rate * 24 <= 1.2 * total_daily_basal
      derivation: basal_rate is U/hr; x 24 h/day gives U/day, the unit of
      total_daily_basal; the 20% slack covers ...
    <cite:... | evidence: "...">

Predicate language
------------------
A Python expression restricted (by AST whitelist) to: schema parameter
names, numeric / string / bool constants, arithmetic (+ - * / ** %),
comparisons (chained allowed, ``==``/``!=``/``in``/``not in`` for options),
``and`` / ``or`` / ``not``, the conditional expression, indexing a list
parameter with a constant (``lunch_carb_range[1]``) and the functions
``abs, min, max, sqrt, log, exp, round``. Nothing else: no attributes, no
calls to anything else, no names that are not schema parameters.

Evaluation returns ``None`` ("not applicable") when a referenced parameter
is absent / null in the candidate or the arithmetic fails (division by
zero), ``True`` when satisfied and ``False`` when violated. A rule that is
not applicable never rejects.

Mechanical sanity check at write time: the predicate is evaluated on
uniform samples from the schema's box (ranges / options / booleans) and
must be neither always true nor always false there — a predicate the
schema already guarantees, or one that would reject everything, is a
mistake, not a constraint.
"""

from __future__ import annotations

import ast
import logging
import math
import random
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Mapping

logger = logging.getLogger(__name__)

CONSTRAINT_KEY = "constraint:"
DERIVATION_KEY = "derivation:"
_TAG = re.compile(r"^\s*\[(HARD|SOFT)\]\s*", re.IGNORECASE)
_CITE = re.compile(r"<cite:(.*?)>")

_ALLOWED_FUNCS: dict[str, Any] = {
    "abs": abs, "min": min, "max": max, "round": round,
    "sqrt": math.sqrt, "log": math.log, "exp": math.exp,
}
_ALLOWED_NODES = (
    ast.Expression, ast.BoolOp, ast.And, ast.Or, ast.UnaryOp, ast.Not, ast.USub, ast.UAdd,
    ast.BinOp, ast.Add, ast.Sub, ast.Mult, ast.Div, ast.Pow, ast.Mod,
    ast.Compare, ast.Eq, ast.NotEq, ast.Lt, ast.LtE, ast.Gt, ast.GtE, ast.In, ast.NotIn,
    ast.Name, ast.Load, ast.Constant, ast.Call, ast.Tuple, ast.List, ast.IfExp, ast.Subscript,
)


class PredicateError(ValueError):
    """The expression is not a valid predicate (reason in the message)."""


@dataclass(frozen=True)
class Predicate:
    expr: str
    params: tuple[str, ...]
    code: Any = field(repr=False, compare=False)
    # Constant string keys the expression subscripts out of an ``object`` param,
    # as ``{param: {key: "array" | "scalar"}}``. The schema cannot tell us which
    # keys a free-form dict parameter may hold, so the triviality sampler builds
    # its dicts out of exactly the keys the expression itself names.
    dict_keys: dict[str, dict[str, str]] = field(default_factory=dict, repr=False, compare=False)
    # Numeric literals each parameter is directly compared against, as
    # ``{param: (literal, ...)}``. The triviality sampler pins parameters to
    # these when they fall inside the schema range, so an exact pin such as
    # ``duration_s == 68.6`` is testable instead of "always false", while a unit
    # error such as ``duration_s == 68600`` still is.
    param_consts: dict[str, tuple[float, ...]] = field(default_factory=dict, repr=False, compare=False)

    def evaluate(self, values: Mapping[str, Any]) -> bool | None:
        env: dict[str, Any] = {}
        for p in self.params:
            v = values.get(p)
            if v is None:
                return None
            env[p] = v
        try:
            result = eval(self.code, {"__builtins__": {}, **_ALLOWED_FUNCS}, env)  # noqa: S307 - AST-whitelisted
        except (ZeroDivisionError, ValueError, TypeError, IndexError, KeyError, OverflowError):
            return None
        if isinstance(result, bool):
            return result
        return None


def compile_predicate(expr: str, *, known_params: set[str] | None = None) -> Predicate:
    """Parse and whitelist ``expr``; raise :class:`PredicateError` otherwise."""
    text = " ".join((expr or "").split())
    if not text:
        raise PredicateError("empty constraint expression")
    try:
        tree = ast.parse(text, mode="eval")
    except SyntaxError as exc:
        raise PredicateError(f"not a valid expression: {exc.msg}") from None
    names: list[str] = []
    # Subscript bases that are themselves indexed by an integer, e.g. the
    # ``d['KEY']`` in ``d['KEY'][0]`` — that tells us ``d['KEY']`` is a sequence.
    int_indexed: set[int] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Subscript) and _const_index(node) is not None \
                and isinstance(_const_index(node), int):
            int_indexed.add(id(node.value))
    dict_keys: dict[str, dict[str, str]] = {}
    param_consts: dict[str, list[float]] = {}
    for node in ast.walk(tree):
        # `duration_s == 68.6`, `0.6 <= bi_mu <= 1.2`: attach every numeric
        # literal of a comparison to the bare parameter names it compares.
        if isinstance(node, ast.Compare):
            operands = [node.left, *node.comparators]
            bare = [o.id for o in operands if isinstance(o, ast.Name)]
            lits = [v for v in (_num_literal(o) for o in operands) if v is not None]
            for b in bare:
                param_consts.setdefault(b, []).extend(lits)
    for node in ast.walk(tree):
        if not isinstance(node, _ALLOWED_NODES):
            raise PredicateError(f"'{type(node).__name__}' is not allowed in a constraint expression")
        if isinstance(node, ast.Call):
            if not isinstance(node.func, ast.Name) or node.func.id not in _ALLOWED_FUNCS:
                raise PredicateError("only abs/min/max/round/sqrt/log/exp may be called")
            if node.keywords:
                raise PredicateError("keyword arguments are not allowed")
        if isinstance(node, ast.Subscript):
            idx = _const_index(node)
            if idx is None:
                raise PredicateError("only constant integer or string indexing is allowed")
            if isinstance(idx, str):
                # ``custom_B_overrides['R_ELBOW__R_WRIST'][0]`` — a dict-valued
                # (``object``) parameter keyed by a literal name.
                if not isinstance(node.value, ast.Name):
                    raise PredicateError("string indexing is only allowed directly on a parameter")
                shape = "array" if id(node) in int_indexed else "scalar"
                dict_keys.setdefault(node.value.id, {})[idx] = shape
        if isinstance(node, ast.Constant) and not isinstance(node.value, (int, float, str, bool)):
            raise PredicateError(f"constant {node.value!r} is not allowed")
        if isinstance(node, ast.Name):
            if node.id in _ALLOWED_FUNCS:
                continue
            if node.id not in names:
                names.append(node.id)
    if not names:
        raise PredicateError("the expression references no schema parameter")
    if known_params is not None:
        unknown = [n for n in names if n not in known_params]
        if unknown:
            raise PredicateError(f"unknown parameter(s) {unknown}; use exact schema parameter names")
    top = tree.body
    if not isinstance(top, (ast.Compare, ast.BoolOp, ast.UnaryOp, ast.IfExp)):
        raise PredicateError("the expression must be a comparison / boolean combination, not a bare value")
    code = compile(tree, "<constraint>", "eval")
    return Predicate(expr=text, params=tuple(names), code=code, dict_keys=dict_keys,
                     param_consts={k: tuple(dict.fromkeys(v)) for k, v in param_consts.items() if v})


def _num_literal(node: ast.AST) -> float | None:
    """The numeric value of a literal operand, or None. ``-9.8`` parses as a
    unary minus over ``9.8``, so a bare Constant check would miss it."""
    if isinstance(node, ast.UnaryOp) and isinstance(node.op, (ast.USub, ast.UAdd)):
        inner = _num_literal(node.operand)
        return None if inner is None else (-inner if isinstance(node.op, ast.USub) else inner)
    if isinstance(node, ast.Constant) and isinstance(node.value, (int, float)) \
            and not isinstance(node.value, bool):
        return float(node.value)
    return None


def _const_index(node: ast.Subscript) -> int | str | None:
    """The literal int / str a subscript uses, or None when it is not a literal."""
    sl = node.slice
    if isinstance(sl, ast.Constant) and isinstance(sl.value, bool):
        return None
    if isinstance(sl, ast.Constant) and isinstance(sl.value, (int, str)):
        return sl.value
    return None


# ── Schema-box sampling + triviality check ─────────────────────────────


def _sample_param(spec: Any, rng: random.Random, *,
                  keys: Mapping[str, str] | None = None,
                  consts: tuple[float, ...] = (), force_const: bool = False) -> Any:
    ptype = str(getattr(spec, "type", "") or "")
    opts = getattr(spec, "options", None)
    rng_ = getattr(spec, "range", None)
    if ptype in ("bool", "boolean"):
        return rng.random() < 0.5
    if ptype in ("object", "dict"):
        # A free-form dict parameter (wimusim's custom_B/P/H_overrides). The
        # schema gives no key list, so we build the dict from the keys the
        # expression itself names, and leave each one out ~25% of the time so
        # that "key present" guards are exercised in both directions.
        if not keys:
            return {}
        out: dict[str, Any] = {}
        for key, shape in keys.items():
            if rng.random() < 0.25:
                continue
            out[key] = [rng.uniform(0.01, 1.0) for _ in range(3)] if shape == "array" \
                else rng.uniform(0.01, 1.0)
        return out
    if opts:
        return rng.choice(list(opts))
    if rng_ is not None:
        lo, hi = float(rng_[0]), float(rng_[1])
        draw = (lambda: rng.randint(int(math.ceil(lo)), int(math.floor(hi)))) if "int" in ptype and "float" not in ptype \
            else (lambda: rng.uniform(lo, hi))
        # The real sampler lands exactly on a range endpoint far more often
        # than a uniform draw does (a [0, 0] duration means "no session";
        # a [v, v] point range; multipliers pinned to 0): put ~15% of the
        # mass on the endpoints so sentinel-style predicates such as
        # `running_duration[1] == 0` are testable, not "always false".
        # An exact pin such as `duration_s == 68.6` is a legitimate constraint,
        # but a uniform draw over [0.5, 600] never lands on 68.6, so without
        # this the triviality check would call it "false for every sample".
        # Pinning to the expression's own literals makes it testable while a
        # genuine unit error (`duration_s == 68600`, outside the range) still
        # never becomes true.
        in_range = [c for c in consts if lo <= c <= hi]
        r = rng.random()
        if force_const and in_range:
            # Correlated across the whole row: `gravity_x == 0 and gravity_y == 0
            # and gravity_z == -9.8` needs all three pinned in the SAME sample,
            # and independent per-parameter pinning makes that vanishingly rare.
            pin = rng.choice(in_range)
        elif r < 0.10:
            pin = lo
        elif r < 0.15:
            pin = hi
        else:
            pin = None
        if ptype.startswith("array"):
            if pin is not None:
                return [pin, pin]
            a, b = draw(), draw()
            return [min(a, b), max(a, b)]
        return draw() if pin is None else (int(pin) if "int" in ptype and "float" not in ptype else pin)
    return None


def sample_schema_box(schema: Any, params: tuple[str, ...] | list[str], *, n: int = 2000,
                      seed: int = 0, dict_keys: Mapping[str, Mapping[str, str]] | None = None,
                      param_consts: Mapping[str, tuple[float, ...]] | None = None) -> list[dict[str, Any]]:
    rng = random.Random(seed)
    specs = {p: schema.parameters.get(p) for p in params}
    keys = dict_keys or {}
    pconsts = param_consts or {}
    out: list[dict[str, Any]] = []
    for _ in range(n):
        # ~15% of rows pin every parameter to a literal the expression compares
        # it against, so exact-pin constraints over several parameters are
        # reachable instead of astronomically unlikely.
        force = rng.random() < 0.15
        row = {}
        for p, spec in specs.items():
            row[p] = _sample_param(spec, rng, keys=keys.get(p), consts=pconsts.get(p, ()),
                                   force_const=force) if spec is not None else None
        out.append(row)
    return out


def triviality_report(pred: Predicate, schema: Any, *, n: int = 2000, seed: int = 0) -> dict[str, Any]:
    """Fractions of True / False / not-applicable over the schema box."""
    rows = sample_schema_box(schema, pred.params, n=n, seed=seed,
                             dict_keys=pred.dict_keys, param_consts=pred.param_consts)
    t = f = na = 0
    for row in rows:
        r = pred.evaluate(row)
        if r is True:
            t += 1
        elif r is False:
            f += 1
        else:
            na += 1
    total = max(1, len(rows))
    return {"true": t / total, "false": f / total, "not_applicable": na / total, "n": len(rows)}


def triviality_error(pred: Predicate, schema: Any, *, n: int = 2000, seed: int = 0) -> str | None:
    """None when the predicate is a real constraint over the schema box."""
    rep = triviality_report(pred, schema, n=n, seed=seed)
    if rep["not_applicable"] > 0.5:
        return (f"the expression cannot be evaluated on {rep['not_applicable']:.0%} of schema-box samples "
                f"(missing parameter values or arithmetic errors); it must be well-defined for the parameters it names")
    if rep["true"] >= 0.999:
        return ("the expression is true for every sampled combination inside the schema ranges: "
                "the schema already guarantees it, so it is not a constraint")
    if rep["false"] >= 0.999:
        return ("the expression is false for every sampled combination inside the schema ranges: "
                "it would reject every candidate (wrong unit or wrong direction?)")
    return None


# ── Memory parsing ─────────────────────────────────────────────────────


@dataclass
class BulletBlock:
    """One bullet with its indented continuation lines and its citation."""

    bullet: str                  # the "- [HARD] ..." line, stripped
    extras: dict[str, str] = field(default_factory=dict)   # constraint / derivation
    citation: str = ""
    evidence: str = ""           # the quote in the cite line (``| evidence: "..."``)

    @property
    def text(self) -> str:
        return _TAG.sub("", self.bullet.lstrip("-*• ").strip())

    @property
    def tag(self) -> str:
        m = _TAG.match(self.bullet.lstrip("-*• "))
        return m.group(1).upper() if m else "HARD"

    @property
    def constraint(self) -> str:
        return self.extras.get("constraint", "")

    @property
    def derivation(self) -> str:
        return self.extras.get("derivation", "")


def parse_bullet_blocks(body: str) -> list[BulletBlock]:
    """Bullets of a section body with their continuation lines; each block's
    citation is the first ``<cite:...>`` line after it (``append_memory``
    writes bullets followed by their cite line), or the last one seen."""
    blocks: list[BulletBlock] = []
    pending: list[BulletBlock] = []
    last_cite = ""
    for line in (body or "").splitlines():
        st = line.strip()
        if not st:
            continue
        if st.startswith(("-", "*", "•")):
            b = BulletBlock(bullet=st)
            pending.append(b)
            blocks.append(b)
            continue
        low = st.lower()
        if pending and (low.startswith(CONSTRAINT_KEY) or low.startswith(DERIVATION_KEY)):
            key = "constraint" if low.startswith(CONSTRAINT_KEY) else "derivation"
            val = st.split(":", 1)[1].strip()
            prev = pending[-1].extras.get(key)
            pending[-1].extras[key] = (prev + " " + val) if prev else val
            continue
        m = _CITE.search(st)
        if m:
            cite, _, ev = m.group(1).partition(" | evidence:")
            last_cite = cite.strip()
            ev = ev.strip().strip('"').strip()
            for b in pending:
                b.citation = last_cite
                b.evidence = ev
            pending = []
            continue
        # A continuation line of a wrapped derivation (indented prose).
        if pending and line.startswith("  ") and pending[-1].extras.get("derivation"):
            pending[-1].extras["derivation"] += " " + st
    for b in pending:
        b.citation = last_cite
    return blocks


def render_bullet_block(b: BulletBlock, *, tag: str | None = None) -> str:
    lines = [f"- [{(tag or b.tag).upper()}] {b.text}"]
    if b.constraint:
        lines.append(f"  constraint: {b.constraint}")
    if b.derivation:
        lines.append(f"  derivation: {b.derivation}")
    return "\n".join(lines)


@dataclass
class ConstraintRule:
    section: str
    statement: str
    tag: str
    expr: str
    derivation: str
    citation: str
    predicate: Predicate | None = None
    error: str = ""

    @property
    def label(self) -> str:
        return f"[{self.section}] {self.statement} :: {self.expr}"


def parse_constraint_rules(text: str) -> list[ConstraintRule]:
    from agents.simulator.memory.global_memory import parse_sections
    rules: list[ConstraintRule] = []
    for title, body in parse_sections(text or "").items():
        for b in parse_bullet_blocks(body):
            if b.constraint:
                rules.append(ConstraintRule(section=title, statement=b.text, tag=b.tag, expr=b.constraint,
                                            derivation=b.derivation, citation=b.citation))
    return rules


def compile_rules(rules: list[ConstraintRule], *, known_params: set[str] | None) -> list[ConstraintRule]:
    for r in rules:
        try:
            r.predicate = compile_predicate(r.expr, known_params=known_params)
        except PredicateError as exc:
            r.error = str(exc)
            logger.warning("constraint %r skipped: %s", r.expr, exc)
    return rules


def load_enforced_constraints(workspace: Path | str, engine_name: str, *, curated_dir: Path | None = None,
                              known_params: set[str] | None = None,
                              tags: tuple[str, ...] = ("HARD",),
                              user_query: str | None = None) -> list[ConstraintRule]:
    """Executable constraints with one of ``tags`` (default: the HARD ones
    Python enforces) from the verified memory view (``MEMORY.verified.md``;
    raw ``MEMORY.md`` when no verification ran), the human-curated
    ``constraints/<engine>.md`` and — when ``user_query`` is given — the
    scenario constraints written for THAT query
    (``query_constraints/<fingerprint>.md``; a different query never sees
    them)."""
    from agents.simulator.memory.global_memory import GlobalMemory
    from agents.simulator.pipeline.memory_block import CONSTRAINTS_DIR
    mem = GlobalMemory(workspace=Path(workspace), engine_name=engine_name)
    verified = mem.dir / "MEMORY.verified.md"
    texts: list[tuple[str, str]] = []
    if verified.exists():
        texts.append(("verified", verified.read_text(encoding="utf-8")))
    elif mem.exists():
        texts.append(("raw", mem.read()))
    curated = (curated_dir or CONSTRAINTS_DIR) / f"{engine_name}.md"
    if curated.exists():
        texts.append(("curated", curated.read_text(encoding="utf-8")))
    if user_query:
        qtext = mem.read_query_constraints(user_query)
        if qtext.strip():
            texts.append(("query", qtext))
    rules: list[ConstraintRule] = []
    for origin, text in texts:
        for r in parse_constraint_rules(text):
            if r.tag not in tags:
                continue
            if origin in ("curated", "query"):
                r.section = f"{r.section} ({origin})"
            rules.append(r)
    return [r for r in compile_rules(rules, known_params=known_params) if r.predicate is not None]


def explain(pred: Predicate, values: Mapping[str, Any]) -> str:
    """Numbers behind a verdict: every comparison operand of the predicate
    evaluated on ``values`` (``basal_rate * 24 = 31.2; 0.5 * total_daily_basal
    = 10.46``) plus the parameter values, so a reviser does not have to do
    the arithmetic itself."""
    try:
        tree = ast.parse(pred.expr, mode="eval")
    except SyntaxError:
        return ""
    env = {"__builtins__": {}, **_ALLOWED_FUNCS}
    vals = {p: values.get(p) for p in pred.params}
    if any(v is None for v in vals.values()):
        return ""
    parts: list[str] = []
    seen: set[str] = set()
    for node in ast.walk(tree):
        if not isinstance(node, ast.Compare):
            continue
        for operand in [node.left, *node.comparators]:
            src = ast.unparse(operand)
            if src in seen or isinstance(operand, ast.Constant):
                continue
            seen.add(src)
            try:
                v = eval(compile(ast.Expression(operand), "<explain>", "eval"), env, dict(vals))  # noqa: S307
            except Exception:
                continue
            parts.append(f"{src} = {v:.4g}" if isinstance(v, (int, float)) and not isinstance(v, bool) else f"{src} = {v!r}")
    shown = "; ".join(parts)
    pv = ", ".join(f"{k}={v:.4g}" if isinstance(v, (int, float)) and not isinstance(v, bool) else f"{k}={v!r}" for k, v in vals.items())
    return f"{shown} (with {pv})" if shown else f"(with {pv})"


def violations(rules: list[ConstraintRule], params: Mapping[str, Any], *, explained: bool = False) -> list[str]:
    """Labels of the rules ``params`` violate (not-applicable rules pass)."""
    out: list[str] = []
    for r in rules:
        if r.predicate is None:
            continue
        if r.predicate.evaluate(params) is False:
            out.append(r.label + (f" — currently: {explain(r.predicate, params)}" if explained else ""))
    return out


_NUM_RE = re.compile(r"(?<![\d.])(?:\d+(?:\.\d+)?|\.\d+)")


def numbers_in(text: str) -> set[float]:
    out: set[float] = set()
    for m in _NUM_RE.finditer(text or ""):
        try:
            out.add(float(m.group(0)))
        except ValueError:
            pass
    return out


_STATEMENT_FREE = {0.0, 1.0, 2.0, 100.0}


def unexplained_statement_numbers(statement: str, *, sources: list[str]) -> list[float]:
    """Numbers in the human-readable ``statement`` with no counterpart in
    ``sources`` (evidence, derivation, predicate). The statement is prose, so
    it may restate a sourced number as a percentage (``0.05 g`` -> ``5% of g``)
    or rounded (``45.5-51%`` -> ``45-51%``): a number counts as explained when
    some sourced y, y*100 or y/100 lies within one unit of the statement
    number's last written digit. The predicate's own numbers are checked
    strictly elsewhere (:func:`unexplained_numbers`)."""
    pool: set[float] = set()
    for s in sources:
        for y in numbers_in(s):
            pool.update((y, y * 100.0, y / 100.0))
    missing: list[float] = []
    for m in _NUM_RE.finditer(statement or ""):
        tok = m.group(0)
        try:
            x = float(tok)
        except ValueError:
            continue
        if x in _STATEMENT_FREE:
            continue
        unit = 10.0 ** -(len(tok.split(".", 1)[1]) if "." in tok else 0)
        if not any(abs(x - v) < unit - 1e-9 for v in pool):
            missing.append(x)
    return sorted(set(missing))


def unexplained_numbers(expr: str, *, evidence: str, derivation: str) -> list[float]:
    """Numbers used in the predicate that neither the evidence quote nor the
    derivation states (0, 1, 2 and 100 are arithmetic conventions)."""
    have = numbers_in(evidence) | numbers_in(derivation) | {0.0, 1.0, 2.0, 100.0}
    return sorted(v for v in numbers_in(expr) if v not in have)
