"""Leaf samplers for each PARAMETERS.json type + the batch driver.

Exposes :func:`sample_candidates` which is the single entry point called by
``pipeline/sample.py``. It orchestrates:

  1. Path-root value allocation (path-split across N candidates) via
     :func:`allocate_path_split`, then a per-root shuffle (seeded from
     ``plan.seed``) so that several roots are not block-correlated across
     candidate indices.
  2. Topological walk of the dependency graph.
  3. Per-param dispatch to the appropriate leaf sampler.
  4. conflicts_with cascade (nullify mutually-exclusive siblings).
  5. Post-assignment engine validation via ``BaseEngine.validate_params``.

The leaf samplers (``sample_int``, ``sample_float``, ``sample_enum``, ...)
are also used standalone by unit tests.
"""

from __future__ import annotations

import math
import random
from dataclasses import dataclass
from typing import Any, Callable

from .constraints import DependencyGraph, allocate_path_split
from .schema import EngineSchema, ParamSpec


# Log-uniform sampling kicks in when the range spans at least this factor.
_LOG_UNIFORM_SPAN = 100.0
# Bias multiplier for default options when no range is provided on numeric params.
_NUMERIC_NO_RANGE_JITTER = 0.30
# Excitation-ramp templates used by neuromotion's excitation_profile and similar.
_RAMP_TEMPLATES: tuple[tuple[float, ...], ...] = (
    (0.0, 1.0, 0.0),
    (1.0, 1.0, 1.0, 1.0),
    (0.0, 1.0, 0.5, 0.0),
    (0.0, 0.5, 1.0, 0.5, 0.0),
)


# ════════════════════════════════════════════════════════════════════
# Leaf samplers (pure functions of ParamSpec + rng)
# ════════════════════════════════════════════════════════════════════


def sample_int(spec: ParamSpec, rng: random.Random) -> int:
    if spec.range is not None:
        lo, hi = spec.range
        if lo == hi:
            return int(lo)
        span = hi / lo if lo > 0 else 0
        if span >= _LOG_UNIFORM_SPAN:
            x = math.exp(rng.uniform(math.log(max(lo, 1e-12)), math.log(hi)))
            return max(int(lo), min(int(hi), int(round(x))))
        return rng.randint(int(lo), int(hi))

    if isinstance(spec.default, (int, float)):
        base = int(spec.default)
        jitter = max(1, int(abs(base) * _NUMERIC_NO_RANGE_JITTER))
        return base + rng.randint(-jitter, jitter)
    return 0


def sample_float(spec: ParamSpec, rng: random.Random) -> float:
    if spec.range is not None:
        lo, hi = spec.range
        if lo == hi:
            return float(lo)
        span = hi / lo if lo > 0 else 0
        if span >= _LOG_UNIFORM_SPAN:
            return math.exp(rng.uniform(math.log(max(lo, 1e-12)), math.log(hi)))
        return rng.uniform(lo, hi)

    if isinstance(spec.default, (int, float)):
        base = float(spec.default)
        return base * (1.0 + rng.uniform(-_NUMERIC_NO_RANGE_JITTER, _NUMERIC_NO_RANGE_JITTER))
    return 0.0


def sample_bool(spec: ParamSpec, rng: random.Random) -> bool:
    return rng.random() < 0.5


def sample_enum(spec: ParamSpec, rng: random.Random) -> Any:
    if not spec.options:
        return spec.default
    return rng.choice(list(spec.options))


def sample_string(spec: ParamSpec, rng: random.Random) -> str:
    if spec.options:
        return rng.choice(list(spec.options))
    return str(spec.default) if spec.default is not None else ""


def sample_array_string(spec: ParamSpec, rng: random.Random) -> list[str]:
    """Random non-empty subset of options. Preserves option order."""
    if not spec.options:
        return list(spec.default or [])
    opts = list(spec.options)
    k = rng.randint(1, len(opts))
    picked = rng.sample(opts, k)
    # Preserve original option order.
    return [o for o in opts if o in picked]


def sample_array_numeric(
    spec: ParamSpec, rng: random.Random, *, is_int: bool
) -> list:
    """Numeric array sampling.

    If the param name hints at a ramp/profile (excitation_profile-style), pick
    from :data:`_RAMP_TEMPLATES` and scale into range. Otherwise sample a
    length near the default's and draw each element independently.
    """
    default = spec.default or []
    # Ramp-like arrays (neuromotion.excitation_profile, etc.) benefit from
    # template-based sampling for realism.
    looks_like_ramp = (
        spec.semantic_role in {"excitation_pattern", "movement_trajectory", "ramp"}
        or "profile" in spec.name
        or "ramp" in spec.name
    )
    if looks_like_ramp and spec.range is not None:
        lo, hi = spec.range
        template = rng.choice(_RAMP_TEMPLATES)
        peak = rng.uniform(max(lo, 0.1), hi)
        values = [max(lo, min(hi, peak * t)) for t in template]
        return [int(round(v)) for v in values] if is_int else values

    # Length: default length ± 1, minimum 1. But 2-element defaults almost
    # always encode a ``[min, max]`` invariant the engine relies on — never
    # vary that to 1 or 3 elements.
    default_len = max(1, len(default) if isinstance(default, list) else 3)
    if default_len == 2:
        length = 2
    else:
        length = max(1, default_len + rng.choice([-1, 0, 0, 1]))
    lo, hi = (spec.range or (0.0, 1.0))

    # sample_as_point: 2-element [min, max] params (carb_range, time_range)
    # where each candidate should pin to ONE deterministic value. Draw a
    # single v from spec.range and emit [v, v].
    if spec.sample_as_point and default_len == 2:
        v = rng.randint(int(lo), int(hi)) if is_int else rng.uniform(lo, hi)
        if lo == hi:
            v = int(lo) if is_int else float(lo)
        return [v, v]

    values = []
    for _ in range(length):
        if is_int:
            values.append(rng.randint(int(lo), int(hi)) if lo != hi else int(lo))
        else:
            values.append(rng.uniform(lo, hi))
    # 2-element numeric arrays are almost always [min, max] pairs (meal carb
    # ranges, time windows, depth_range, etc.). Sort ascending so the
    # invariant min <= max always holds.
    if len(values) == 2:
        values = sorted(values)
    return values


def sample_object(
    spec: ParamSpec,
    rng: random.Random,
    bank: list[dict] | None = None,
) -> dict | None:
    """Sample a dict-typed parameter.

    If the bank provides concrete pool entries for this parameter, 50% of the
    time we pick one. Otherwise return the schema default — including ``None``
    when default is ``None`` (meaning "engine builds this from a preset or
    auto-derives"). Returning an empty ``{}`` would often wipe out that
    preset and fail downstream (e.g. virtualhome.custom_graph: None means
    "use the apartment preset"; ``{}`` means "use an EMPTY graph").
    """
    if bank and rng.random() < 0.5:
        return dict(rng.choice(bank))
    if isinstance(spec.default, dict):
        return dict(spec.default)
    # default is None (or some other non-dict scalar) — honor it.
    return spec.default


def sample_array_object(
    spec: ParamSpec,
    rng: random.Random,
    bank: list[dict] | None = None,
    max_count: int | None = None,
) -> list[dict]:
    """Sample an ``array[object]`` parameter.

    Strategy: draw count ``k`` in ``[0, max_count]``; pick ``k`` entries from
    the LLM-generated bank without replacement. If no bank is available,
    return an empty list (safe fallback that still lets the engine run).
    """
    if not bank:
        return []
    ceiling = min(len(bank), max_count if max_count is not None else len(bank))
    ceiling = max(0, ceiling)
    if ceiling == 0:
        return []
    k = rng.randint(0, ceiling)
    if k == 0:
        return []
    picks = rng.sample(bank, k)
    return [dict(p) for p in picks]


# ════════════════════════════════════════════════════════════════════
# Dispatch + batch driver
# ════════════════════════════════════════════════════════════════════


def _dispatch_leaf(
    spec: ParamSpec,
    rng: random.Random,
    bank: list | None,
    array_object_max_count: int,
) -> Any:
    """Route a ParamSpec to the right leaf sampler.

    If the bank supplies concrete entries for this param name, **the bank
    takes priority** regardless of type. This lets ``array[string]``
    params like virtualhome.script (freeform verb lines, no ``options``
    list) consume bank_synth's LLM-generated pool instead of falling back
    to ``default=[]``.
    """
    t = spec.type
    # array[object] keeps its own semantics: bank entries are SINGLE items,
    # and we sample a count of them. All other types with a bank pick ONE
    # bank entry as the full value.
    if bank and t == "array[object]":
        return sample_array_object(
            spec, rng, bank=bank, max_count=array_object_max_count
        )
    if bank:
        return _deepcopy_pick(rng.choice(bank))
    if t == "int":
        return sample_int(spec, rng)
    if t == "float":
        return sample_float(spec, rng)
    if t == "bool":
        return sample_bool(spec, rng)
    if t == "string":
        return sample_string(spec, rng)
    if t == "object":
        return sample_object(spec, rng, bank=None)
    if t == "array[string]":
        return sample_array_string(spec, rng)
    if t == "array[float]":
        return sample_array_numeric(spec, rng, is_int=False)
    if t == "array[int]":
        return sample_array_numeric(spec, rng, is_int=True)
    if t == "array[object]":
        return sample_array_object(
            spec, rng, bank=None, max_count=array_object_max_count
        )
    return spec.default


def _deepcopy_pick(entry: Any) -> Any:
    """Return a deep-ish copy of a bank entry so different candidates don't
    alias the same list/dict object."""
    if isinstance(entry, list):
        return [_deepcopy_pick(x) for x in entry]
    if isinstance(entry, dict):
        return {k: _deepcopy_pick(v) for k, v in entry.items()}
    return entry


@dataclass
class SamplingPlan:
    """Per-engine configuration passed into :func:`sample_candidates`."""

    n_candidates: int = 10
    array_object_max_count: int = 4
    # ``{engine_name: {gate_param: {value: weight}}}`` optional.
    path_split_ratios: dict[str, dict[Any, float]] | None = None
    # ``{param_name: [{...}, ...]}`` from bank_synth Stage 3.
    param_bank: dict[str, list[dict]] | None = None
    # Joint pools: ``{"p1+p2": [{"p1": v, "p2": v}, ...]}``. One entry is
    # drawn per candidate and ALL its parameters are set together, so a
    # constraint tying them (exactly one exercise session; ISF vs ICR) can
    # be honoured — independent per-parameter draws cannot.
    joint_bank: dict[str, list[dict]] | None = None
    # Pre-seeded RNG for reproducibility. If None, a fresh Random() is created.
    seed: int | None = None


def _root_candidate_values(spec: ParamSpec) -> list[Any]:
    """Return the candidate "gate" values we want to split N across for a root."""
    if spec.type == "bool":
        return [True, False]
    if spec.type in ("string", "int") and spec.options:
        return list(spec.options)
    # conflicts_with owner where type is e.g. array[string]: the gate is
    # "set vs. unset" (non-null vs. null). We represent this with a special
    # sentinel: None = null path; <sampled> = set path.
    # Caller handles the sampled branch by calling the leaf sampler separately.
    return [None, "<SAMPLE>"]


def sample_candidates(
    schema: EngineSchema,
    graph: DependencyGraph,
    plan: SamplingPlan,
) -> list[dict[str, Any]]:
    """Generate ``plan.n_candidates`` candidate parameter dicts for one engine.

    Each candidate is a dict of param_name → sampled value. conflicts_with
    cascades are applied: if a "set-or-null" root is assigned a value, all
    params it conflicts with are explicitly set to ``None``. Dependents whose
    gates are off are skipped (omitted from the dict, so ``validate_params``
    falls back to the schema default).
    """
    rng = random.Random(plan.seed)
    n = plan.n_candidates
    order = graph.topo_order()

    # ── Per-root path-split assignments ──────────────────────────────
    # allocate_path_split returns contiguous blocks ([v1]*k1 + [v2]*k2 ...).
    # With several roots, candidate i would land on the first value of every
    # root simultaneously (block correlation). Each root's list is therefore
    # shuffled with a dedicated RNG derived from plan.seed: the per-root value
    # counts are unchanged, the leaf-sampling stream (``rng`` above) is not
    # consumed, and a fixed seed still yields a deterministic assignment.
    split_rng = random.Random(None if plan.seed is None else f"path_split:{plan.seed}")
    root_assignments: dict[str, list[Any]] = {}
    for root in graph.path_roots:
        spec = schema.parameters[root]
        values = _root_candidate_values(spec)
        ratios = None
        if plan.path_split_ratios:
            engine_ratios = plan.path_split_ratios.get(schema.engine, {})
            ratios = engine_ratios.get(root)
        assignment = allocate_path_split(n, values, ratios)
        split_rng.shuffle(assignment)
        root_assignments[root] = assignment

    # ── Build each candidate ─────────────────────────────────────────
    candidates: list[dict[str, Any]] = []
    for i in range(n):
        assigned: dict[str, Any] = {}
        forced_null: set[str] = set()
        # Joint pools: pre-draw one entry per pool; its values override the
        # per-parameter draw below (gates / conflicts still apply).
        preset: dict[str, Any] = {}
        for entries in (plan.joint_bank or {}).values():
            if entries:
                entry = rng.choice(entries)
                if isinstance(entry, dict):
                    preset.update(entry)

        for name in order:
            spec = schema.parameters[name]

            # Skip if conflicts-cascaded to null by a previously-set root.
            if name in forced_null:
                continue

            if name in preset:
                if name in root_assignments or graph.is_active(name, assigned):
                    assigned[name] = preset[name]
                    for nullified in graph.conflicts_nullified_by(name, preset[name]):
                        forced_null.add(nullified)
                continue

            # Path-root handling.
            if name in root_assignments:
                root_val = root_assignments[name][i]
                if root_val == "<SAMPLE>":
                    value = _sample_one(spec, rng, plan)
                elif root_val is None and spec.type != "bool":
                    # null path — store None in ``assigned`` so dependents can
                    # resolve their gates (e.g. ``ignored_when={X: not_null}``)
                    # against the null sentinel. We do NOT add the param to
                    # the output dict: ``forced_null`` plus the final-sweep
                    # below keep None out of the engine params.
                    assigned[name] = None
                    continue
                else:
                    value = root_val
                assigned[name] = value
                for nullified in graph.conflicts_nullified_by(name, value):
                    forced_null.add(nullified)
                continue

            # Dependent: check gates.
            if not graph.is_active(name, assigned):
                continue

            # Priority-aware skip: only `always_set` params are sampled
            # unconditionally. `set_if_mentioned` / `advanced` params are
            # omitted (engine uses its schema default) UNLESS one of two
            # opt-ins fires:
            #   • bank_synth supplied a pool for this param, or
            #   • the param is gated by a path-root that activated this
            #     branch (e.g. pulse `use_custom_patient=True` activates
            #     `weight_kg`/`age`/BPs even though they are
            #     `set_if_mentioned`). is_active above already returned
            #     True, so a path-root in incoming_gates implies the
            #     gating root is on a non-default branch.
            if spec.priority != "always_set":
                bank_has = bool((plan.param_bank or {}).get(name))
                gated_by_path_root = any(
                    g in root_assignments
                    for g in graph.incoming_gates.get(name, set())
                )
                if not bank_has and not gated_by_path_root:
                    continue

            # Non-root leaf sampling.
            value = _sample_one(spec, rng, plan)
            # Skip None so the engine's own default + type coercion path takes
            # over. Engines like wimusim have options=[None, "REALDISP"] where
            # a literal None would be str()-coerced into the string "None".
            if value is None:
                continue
            assigned[name] = value

            # This param may itself trigger conflict cascades.
            for nullified in graph.conflicts_nullified_by(name, value):
                forced_null.add(nullified)

        candidates.append(assigned)

    return candidates


def _sample_one(spec: ParamSpec, rng: random.Random, plan: SamplingPlan) -> Any:
    """Sample a single leaf value, routing array[object]/object to the bank if any."""
    bank_entries: list | None = None
    if plan.param_bank and spec.name in plan.param_bank:
        raw = plan.param_bank[spec.name]
        if isinstance(raw, list):
            bank_entries = list(raw) if raw else None
    return _dispatch_leaf(
        spec, rng, bank=bank_entries, array_object_max_count=plan.array_object_max_count
    )


# ════════════════════════════════════════════════════════════════════
# Validation helper (wraps engine.validate_params to mark invalid candidates)
# ════════════════════════════════════════════════════════════════════


def partition_by_validity(
    candidates: list[dict[str, Any]],
    validator: Callable[[dict], dict],
) -> tuple[list[dict], list[tuple[int, str]]]:
    """Run each candidate through ``validator`` and split into valid / invalid lists.

    Invalid candidates are returned as ``(index, error_message)`` pairs so the
    caller can record them in the blackboard without losing track of ordering.
    """
    valid: list[dict] = []
    invalid: list[tuple[int, str]] = []
    for idx, cand in enumerate(candidates):
        try:
            validator(cand)
            valid.append(cand)
        except Exception as exc:  # ValueError, warnings-as-errors, etc.
            invalid.append((idx, str(exc)))
    return valid, invalid
