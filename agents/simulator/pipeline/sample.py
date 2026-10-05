"""Stage 4 — mechanical sampling.

Builds N candidates from the engine PARAMETERS.json using the python
samplers, populated where needed by the bank from Stage 3. Then validates
each through ``engine.validate_params`` and records invalids as
``status=invalid`` (they skip filter/finalize/execute).

Special handling: neuromotion's bank uses a single ``poses_and_durations``
key that co-generates both the pose sequence and its per-transition
durations (``len(durations) == len(poses) - 1``). Python leaf sampling
can't easily maintain that invariant, so we post-process each candidate
by drawing ONE bank entry and overwriting both ``poses`` and
``durations`` with its contents.
"""

from __future__ import annotations

from typing import Any

import functools
import json
import logging
import random
import re
from pathlib import Path

from agents.simulator.blackboard import BatchBlackboard, Candidate
from agents.simulator.deps import AgentDeps
from agents.simulator.sampling.constraints import build_dependency_graph
from agents.simulator.sampling.samplers import SamplingPlan, sample_candidates
from agents.simulator.sampling.schema import load_engine_schema

logger = logging.getLogger(__name__)


def _drop_unsupported_cohort_path(candidates: list[dict], schema) -> int:
    """Null the preset-path trigger when the chosen model has no preset files.

    Uses the schema's ``cohort_paths`` metadata generically: a path block
    with ``trigger: "<param> is non-null"`` and ``available_models: [...]``
    means ``<param>`` may only be set when ``model_name`` is one of those.
    (mgipsim: patient_names under T1DM.IVP is silently ignored by the engine
    and FAILed by the critic; 5% of a batch.) Returns the number changed.
    """
    import re as _re
    cp = schema.cohort_paths if isinstance(getattr(schema, "cohort_paths", None), dict) else {}
    changed = 0
    for block in cp.values():
        if not isinstance(block, dict):
            continue
        m = _re.match(r"^\s*([A-Za-z0-9_]+)\s+is\s+non-null", str(block.get("trigger", "")), _re.I)
        models = block.get("available_models")
        if not m or not isinstance(models, list):
            continue
        pname = m.group(1)
        for params in candidates:
            if params.get(pname) is not None and params.get("model_name") not in models:
                params[pname] = None
                changed += 1
    return changed


def _bank_entry_ok(entry: Any, spec) -> bool:
    """Is a bank entry inside the parameter's schema options / range?"""
    if spec.options and isinstance(entry, (str, int, float, bool)):
        return entry in set(spec.options)
    if spec.range is not None:
        lo, hi = float(spec.range[0]), float(spec.range[1])
        if isinstance(entry, bool):
            return True
        if isinstance(entry, (int, float)):
            return lo <= float(entry) <= hi
        if isinstance(entry, list) and entry and all(isinstance(x, (int, float)) and not isinstance(x, bool) for x in entry):
            return all(lo <= float(x) <= hi for x in entry)
    return True


def _drop_bank_entries_outside_options(bank: dict, schema) -> dict[str, list]:
    """Remove bank entries whose value is not in the parameter's schema
    options or (for numeric scalars / numeric arrays) outside its range.

    Returns ``{param: [dropped values]}``. Object banks are left to the
    engine-specific sanitizers. Observed: bank_synth proposed ``days: 2``
    (range [1, 1]) and ``bolus_multiplier: 1.5`` (range [0, 1.3]) and every
    candidate that drew them was invalid (10-27 per 100 on mgipsim).
    """
    dropped: dict[str, list] = {}
    for name, entries in list(bank.items()):
        spec = schema.parameters.get(name)
        if spec is None or not isinstance(entries, list):
            continue
        keep = [e for e in entries if _bank_entry_ok(e, spec)]
        bad = [e for e in entries if not _bank_entry_ok(e, spec)]
        if bad:
            dropped[name] = bad
            bank[name] = keep
    return dropped


def _split_joint_pools(bank: dict, schema) -> tuple[dict[str, list[dict]], dict[str, list]]:
    """Pop ``"p1+p2"`` keys out of ``bank``. Keeps entries that are dicts
    naming exactly the key's parameters with values inside their schema
    options / ranges. Returns ``(joint_pools, dropped)``."""
    joint: dict[str, list[dict]] = {}
    dropped: dict[str, list] = {}
    for key in [k for k in bank if isinstance(k, str) and "+" in k]:
        entries = bank.pop(key)
        names = [n.strip() for n in key.split("+") if n.strip()]
        if not isinstance(entries, list) or any(n not in schema.parameters for n in names) or len(names) < 2:
            dropped[key] = entries if isinstance(entries, list) else [entries]
            continue
        keep, bad = [], []
        for e in entries:
            ok = isinstance(e, dict) and set(e) == set(names) and all(_bank_entry_ok(e[n], schema.parameters[n]) for n in names)
            (keep if ok else bad).append(e)
        if bad:
            dropped[key] = bad
        if keep:
            joint[key] = keep
    return joint, dropped


def _filter_bank_by_constraints(bank: dict, joint: dict[str, list[dict]], rules) -> dict[str, int]:
    """Drop pool entries that violate a HARD constraint decidable from the
    entry alone: single-parameter rules against per-parameter pools, and
    rules whose parameters are all inside a joint pool's entry. Returns
    ``{pool_key: dropped_count}``."""
    dropped: dict[str, int] = {}
    for r in rules or []:
        pred = getattr(r, "predicate", None)
        if pred is None:
            continue
        ps = set(pred.params)
        if len(ps) == 1:
            (name,) = tuple(ps)
            entries = bank.get(name)
            if isinstance(entries, list) and entries:
                keep = [e for e in entries if pred.evaluate({name: e}) is not False]
                if len(keep) != len(entries):
                    dropped[name] = dropped.get(name, 0) + len(entries) - len(keep)
                    bank[name] = keep
        for key, entries in list(joint.items()):
            if ps <= set(key.split("+")):
                keep = [e for e in entries if pred.evaluate(e) is not False]
                if len(keep) != len(entries):
                    dropped[key] = dropped.get(key, 0) + len(entries) - len(keep)
                    joint[key] = keep
                    if not keep:
                        del joint[key]
    return dropped


def _fill_missing_active_params(candidates: list[dict], schema, graph, rng: random.Random, plan) -> int:
    """Sample any ``always_set`` parameter that is active for a candidate but
    has no value. Engine-specific post-processing can flip a gate after the
    mechanical sampler ran (mgipsim: ``patient_names`` nulled for a model
    without presets, which makes the demographic_override fields required
    again) and the sampler never revisits them. Returns the number filled."""
    from agents.simulator.sampling.samplers import _sample_one
    filled = 0
    for params in candidates:
        for name, spec in schema.parameters.items():
            if spec.priority != "always_set" or params.get(name) is not None:
                continue
            try:
                if not graph.is_active(name, params):
                    continue
                params[name] = _sample_one(spec, rng, plan)
                filled += 1
            except Exception as exc:
                logger.debug("fill_missing: %s skipped (%s)", name, exc)
    return filled


def run_sample(deps: AgentDeps, bb: BatchBlackboard, *, seed: int | None = None) -> None:
    schema = load_engine_schema(bb.engine_name)
    graph = build_dependency_graph(schema)

    # Detach engine-specific compound bank keys before they reach the sampler.
    bank = dict(bb.param_bank)
    poses_durations_pool = bank.pop("poses_and_durations", None)
    placement_perturbation_pool = bank.pop("placement_perturbation_pair", None)

    # Engine-agnostic bank sanitation: a bank entry for a parameter with a
    # schema `options` list must be one of those options (bank_synth prompts
    # drift behind PARAMETERS.json — e.g. an mgipsim controller that was
    # removed from the schema was still being proposed and made 11% of a
    # batch invalid before any LLM judged it).
    dropped = _drop_bank_entries_outside_options(bank, schema)
    if dropped:
        logger.warning("bank sanitation dropped entries outside schema options / ranges: %s", dropped)
        bb.stats.setdefault("sample", {})["bank_dropped_not_in_options"] = dropped

    # Engine-specific bank sanitation (drop invalid bank entries up front so
    # the sampler doesn't propagate them into N candidates).
    if bb.engine_name == "virtualhome":
        _sanitize_virtualhome_bank(bank)
    elif bb.engine_name == "pulse":
        _sanitize_pulse_bank(bank, schema)

    # Joint pools ("p1+p2") from bank_synth, then HARD-constraint filtering
    # of every pool entry that a rule can judge on its own (single-parameter
    # rules; rules inside one joint entry). Violating entries would only be
    # rejected by Stage 5 anyway, N times over.
    joint, bad_joint = _split_joint_pools(bank, schema)
    if bad_joint:
        logger.warning("joint bank pools dropped malformed / out-of-range entries: %s", bad_joint)
        bb.stats.setdefault("sample", {})["joint_bank_dropped"] = bad_joint
    try:
        from agents.simulator.pipeline.prune import load_batch_constraints
        hard_rules = load_batch_constraints(deps, bb.engine_name, user_query=bb.user_query)
    except Exception as exc:  # pragma: no cover - fail-open
        logger.warning("constraints unavailable for bank filtering: %s", exc)
        hard_rules = []
    by_rule = _filter_bank_by_constraints(bank, joint, hard_rules)
    if by_rule:
        logger.info("bank entries dropped for violating a HARD constraint: %s", by_rule)
        bb.stats.setdefault("sample", {})["bank_dropped_by_constraint"] = by_rule
    if joint:
        bb.stats.setdefault("sample", {})["joint_pools"] = {k: len(v) for k, v in joint.items()}

    plan = SamplingPlan(
        n_candidates=deps.settings.batch.n_candidates,
        param_bank=bank,
        joint_bank=joint or None,
        path_split_ratios=deps.settings.path_split_ratios or None,
        seed=seed,
    )
    sampled = sample_candidates(schema, graph, plan)

    # Engine-specific post-processing.
    if bb.engine_name == "neuromotion" and poses_durations_pool:
        _apply_poses_durations_pool(sampled, poses_durations_pool, seed=seed)
    elif bb.engine_name == "pulse":
        _enforce_pulse_bmi_band(sampled, schema, rng=random.Random(seed))
        _enforce_pulse_pressure_band(sampled, schema, rng=random.Random(seed))
    elif bb.engine_name == "wimusim" and placement_perturbation_pool:
        _apply_placement_perturbation_pool(
            sampled, placement_perturbation_pool, seed=seed
        )
    elif bb.engine_name == "mgipsim":
        _drop_unsupported_cohort_path(sampled, schema)
        _synthesize_mgipsim_demographics(sampled, rng=random.Random(seed), schema=schema)
        _enforce_mgipsim_dose_band(sampled, schema, rng=random.Random(seed))
    elif bb.engine_name == "virtualhome":
        _enforce_virtualhome_pir_timings(sampled, schema, rng=random.Random(seed))

    filled = _fill_missing_active_params(sampled, schema, graph, random.Random(seed), plan)
    if filled:
        logger.info("sample: filled %d always_set value(s) that became active after post-processing", filled)
        bb.stats.setdefault("sample", {})["filled_missing_active"] = filled

    # Run engine.validate_params to mark obvious junk as invalid up front.
    try:
        from engines import EngineRegistry
        engine = EngineRegistry.get(bb.engine_name)
    except Exception as exc:
        logger.warning("Engine %s not loadable for validation: %s", bb.engine_name, exc)
        engine = None

    bb.candidates = []
    for i, params in enumerate(sampled):
        status = "sampled"
        prune_reason: str | None = None
        if engine is not None:
            try:
                engine.validate_params(params)
            except Exception as exc:
                status = "invalid"
                prune_reason = f"validate_params: {exc}"
        if status == "sampled" and bb.engine_name == "pulse":
            bmi_reason = _validate_pulse_patient_bmi(params)
            if bmi_reason is not None:
                status = "invalid"
                prune_reason = bmi_reason
            else:
                pp_reason = _validate_pulse_pulse_pressure(params)
                if pp_reason is not None:
                    status = "invalid"
                    prune_reason = pp_reason
        if status == "sampled" and bb.engine_name == "mgipsim":
            dose_reason = _validate_mgipsim_dose(params)
            if dose_reason is not None:
                status = "invalid"
                prune_reason = dose_reason
        if status == "sampled" and bb.engine_name == "virtualhome":
            vh_reason = _validate_virtualhome_consistency(params)
            if vh_reason is not None:
                status = "invalid"
                prune_reason = vh_reason
        bb.candidates.append(
            Candidate(
                index=i,
                sampled_params=params,
                status=status,
                prune_reason=prune_reason,
            )
        )

    # Keep the bank / fill diagnostics recorded above (this used to overwrite them).
    bb.stats.setdefault("sample", {}).update({
        "n_candidates": len(bb.candidates),
        "invalid": sum(1 for c in bb.candidates if c.status == "invalid"),
    })
    bb.record_stage("stage4_sample")
    bb.persist()


_VH_BARE_VERB_RE = re.compile(r"^\s*([A-Za-z]+)\b")


def _normalize_vh_line(raw: str, supported_verbs: set[str]) -> str:
    """Wrap a leading bare verb in ``[ ]`` if it is a supported VH verb.

    LLMs (notably Haiku) sometimes emit ``WALK kitchen (1)`` instead of
    ``[WALK] kitchen (1)``. validate_script's regex requires the bracketed
    form, so without normalization every line fails and the whole bank
    collapses to empty. We absorb that one common dialect; anything else
    stays as-is so validate_script can flag it.
    """
    if not isinstance(raw, str):
        return raw
    s = raw.lstrip()
    if s.startswith("["):
        return raw
    m = _VH_BARE_VERB_RE.match(s)
    if m and m.group(1).lower() in supported_verbs:
        return f"[{m.group(1)}] {s[m.end():].lstrip()}"
    return raw


def _sanitize_virtualhome_bank(bank: dict) -> None:
    """Normalize bracket form, then drop bank entries that still violate
    the engine's script grammar.

    ``bank_synth`` sometimes emits realistic-sounding verbs (like ``POUR``)
    that are not in :data:`engines.virtualhome.script_grammar.SUPPORTED_VERBS`,
    or omits the ``[ ]`` around the verb. We first normalize the bracket
    form, then run the engine's own ``validate_script`` and keep only
    entries with zero problems. Safer to prune than to fail at
    engine.simulate (3-minute cost).
    """
    try:
        from engines.virtualhome.script_grammar import SUPPORTED_VERBS, validate_script
    except Exception as exc:
        logger.warning("Unable to import validate_script for VH bank: %s", exc)
        return

    # Derive the apartment scene's class_name whitelist so hallucinated
    # objects (chair, bed, toilet, food, sofa, …) are pruned at bank-sanitize
    # time. Sample.py later pairs scripts with the candidate's scene; for
    # virtualhome only 'apartment' is shipped, so the whitelist is stable.
    try:
        from engines.virtualhome.scenes import get_scene
        from engines.virtualhome.script_grammar import class_names_from_graph
        whitelist: set[str] | None = class_names_from_graph(get_scene("apartment"))
    except Exception as exc:
        logger.debug("Unable to derive VH apartment whitelist: %s", exc)
        whitelist = None

    scripts = bank.get("script")
    if not isinstance(scripts, list):
        return
    kept: list = []
    dropped = 0
    for entry in scripts:
        # LLMs sometimes wrap each entry as a dict with the lines under a
        # named key — observed dialects: {"narrative", "lines"},
        # {"description", "entries"}, {"name", "script"}, {"steps": [...]}.
        # Unwrap any of them before validating.
        if isinstance(entry, dict):
            for key in ("lines", "entries", "script", "steps", "actions"):
                value = entry.get(key)
                if isinstance(value, list):
                    entry = value
                    break
        if not isinstance(entry, list):
            dropped += 1
            continue
        normalized = [_normalize_vh_line(line, SUPPORTED_VERBS) for line in entry]
        try:
            problems = validate_script(normalized, known_class_names=whitelist)
        except Exception as exc:
            logger.debug("validate_script raised on entry: %s", exc)
            dropped += 1
            continue
        if problems:
            dropped += 1
            continue
        kept.append(normalized)
    if dropped:
        logger.info(
            "virtualhome bank: kept %d scripts, dropped %d invalid",
            len(kept),
            dropped,
        )
    if scripts and not kept:
        raise ValueError(
            f"virtualhome bank: all {len(scripts)} script entries failed "
            f"validate_script after normalization — bank_synth output unusable. "
            f"Inspect the trace's commit_param_bank arguments to diagnose."
        )
    bank["script"] = kept


# ── virtualhome PIR/scene joint constraints (added 2026-06) ────────────
# Independent sampling can produce non-physical PIR timings (off_delay <
# cooldown — sensor fires OFF before it's done settling) and invalid
# room/object whitelists referencing nonexistent scene entities. Mirrors the
# mgipsim/pulse post-sampling enforcement pattern.

_VH_MIN_DURATION_S = 5.0  # below this, traces are too short to be useful


def _enforce_virtualhome_pir_timings(
    candidates: list[dict],
    schema,
    *,
    rng: random.Random,
) -> None:
    """Clamp ``pir_cooldown_sec`` to ≤ ``pir_off_delay_sec``.

    Both are sampled independently from ``[0, 600]`` s, so combinations like
    cooldown=500 + off_delay=10 are routinely produced. Real PIR sensors have
    cooldown ≤ off_delay: the OFF event fires after the off-delay window, and
    cooldown is the dead time *after* that during which re-trigger is suppressed.
    If we keep cooldown > off_delay, the engine's sensorization fires OFF
    before cooldown elapses, yielding incoherent ON/OFF traces. Clamp rather
    than re-roll so most of the sampled diversity is preserved.

    ``rng`` is accepted for signature parity with the other enforcers.
    """
    for params in candidates:
        cool = params.get("pir_cooldown_sec")
        off = params.get("pir_off_delay_sec")
        if not isinstance(cool, (int, float)) or not isinstance(off, (int, float)):
            continue
        if cool > off:
            params["pir_cooldown_sec"] = off


def _validate_virtualhome_consistency(params: dict) -> str | None:
    """Reject candidates with:
      - ``instrumented_rooms`` / ``instrumented_objects`` referencing entities
        that don't exist in the resolved scene (silently ignored by the engine
        otherwise — confusing logs);
      - ``total_duration_s`` below 5 s (too short to be useful);
      - empty ``enabled_sensor_types`` (engine would produce all-zero traces).
    Returns reason string if rejected, else None. Schema range/type checks are
    handled separately by ``engine.validate_params``.
    """
    enabled = params.get("enabled_sensor_types")
    if isinstance(enabled, list) and len(enabled) == 0:
        return "enabled_sensor_types is empty — would produce all-zero traces"

    dur = params.get("total_duration_s")
    if isinstance(dur, (int, float)) and dur < _VH_MIN_DURATION_S:
        return f"total_duration_s={dur:.1f} < {_VH_MIN_DURATION_S} s minimum"

    # Resolve the scene the engine will use (custom_graph wins over scene preset).
    try:
        from engines.virtualhome.scenes import get_scene
        from engines.virtualhome.script_grammar import class_names_from_graph
    except Exception:
        return None  # can't validate; defer to engine
    custom_graph = params.get("custom_graph")
    scene_name = params.get("scene") or "apartment"
    try:
        graph_dict = custom_graph if custom_graph is not None else get_scene(scene_name)
        known_classes = class_names_from_graph(graph_dict)
    except Exception:
        return None  # scene resolution failed; let engine raise

    # Rooms whitelist: items must be known class names in the scene.
    rooms = params.get("instrumented_rooms") or []
    bad_rooms = [r for r in rooms if isinstance(r, str) and r.lower() not in known_classes]
    if bad_rooms:
        return f"instrumented_rooms references unknown scene entities: {bad_rooms[:3]}"

    objects = params.get("instrumented_objects") or []
    bad_objs = [o for o in objects if isinstance(o, str) and o.lower() not in known_classes]
    if bad_objs:
        return f"instrumented_objects references unknown scene entities: {bad_objs[:3]}"

    return None


def _sanitize_pulse_bank(bank: dict, schema) -> None:
    """Drop pulse ``conditions`` / ``timed_actions`` entries that don't
    match the engine schema's item_schema (wrong ``type``, unknown
    per-type fields, not a dict).

    LLMs sometimes emit the long condition name
    ("ChronicObstructivePulmonaryDisease" instead of "COPD") or invent
    field names ("arrhythmia_type" instead of "rhythm"). The engine
    raises at simulate time in those cases. We filter here so only valid
    bank entries propagate into Stage 4.
    """
    for param_name in ("conditions", "timed_actions"):
        entries = bank.get(param_name)
        if not isinstance(entries, list):
            continue
        spec = schema.parameters.get(param_name)
        if spec is None or not spec.item_schema:
            continue
        type_spec = spec.item_schema.get("type", {})
        allowed_types = set(type_spec.get("options") or []) if isinstance(type_spec, dict) else set()
        per_type_fields = spec.item_schema.get("_per_type_fields") or {}
        # Fields that are always allowed on any entry (shared across types).
        shared_fields: set[str] = {k for k in spec.item_schema if not k.startswith("_")}

        kept: list = []
        dropped_samples: list[str] = []
        for entry in entries:
            reason = _validate_pulse_item(entry, allowed_types, per_type_fields, shared_fields)
            if reason is not None:
                if len(dropped_samples) < 3:
                    dropped_samples.append(reason)
                continue
            kept.append(entry)
        if len(kept) != len(entries):
            logger.info(
                "pulse bank: %s kept %d, dropped %d (sample reasons: %s)",
                param_name, len(kept), len(entries) - len(kept), dropped_samples,
            )
        bank[param_name] = kept


def _enforce_pulse_bmi_band(
    candidates: list[dict],
    schema,
    *,
    rng: random.Random,
) -> None:
    """For ``use_custom_patient=True`` candidates, redraw ``weight_kg``
    conditional on ``height_cm`` so BMI lands in [16, 30] ∩ schema range.

    Pulse's adult patient validator hard-rejects BMI outside [16, 30].
    Independent uniform sampling of (height, weight) over their schema ranges
    leaves ~70% of pairs outside the band, wasting candidates. Joint
    construction makes the band hit by construction. If the band intersects
    weight_kg's schema range to an empty interval (extreme heights),
    leave weight_kg untouched — the existing _validate_pulse_patient_bmi
    safety net then flags the candidate as ``invalid``.
    """
    BMI_LO, BMI_HI = 16.0, 30.0
    w_spec = schema.parameters.get("weight_kg")
    w_lo_schema, w_hi_schema = (
        w_spec.range if w_spec and w_spec.range else (40.0, 110.0)
    )
    for params in candidates:
        if not params.get("use_custom_patient"):
            continue
        h = params.get("height_cm")
        if not isinstance(h, (int, float)) or h <= 0:
            continue
        h_m2 = (h / 100.0) ** 2
        w_lo = max(w_lo_schema, BMI_LO * h_m2)
        w_hi = min(w_hi_schema, BMI_HI * h_m2)
        if w_lo <= w_hi:
            params["weight_kg"] = rng.uniform(w_lo, w_hi)


def _enforce_pulse_pressure_band(
    candidates: list[dict],
    schema,
    *,
    rng: random.Random,
) -> None:
    """For ``use_custom_patient=True`` candidates, redraw ``diastolic_pressure_mmhg``
    conditional on ``systolic_pressure_mmhg`` so dbp/sbp stays under Pulse's
    ``narrowestPulseFactor = 0.75`` (SetupPatient.cpp:519). Mirrors
    ``_enforce_pulse_bmi_band``: independent uniform sampling of (sbp, dbp) over
    their schema ranges leaves ~30% of pairs above the 0.75 ratio (e.g. sbp=90
    + dbp=80 ⇒ 0.89). Joint construction makes the band hit by construction.

    Uses 0.74 as the upper factor (one tick under 0.75) to leave a small margin
    against floating-point edge cases at the Pulse C++ boundary.
    """
    PP_FACTOR = 0.74
    d_spec = schema.parameters.get("diastolic_pressure_mmhg")
    d_lo_schema, d_hi_schema = (
        d_spec.range if d_spec and d_spec.range else (60.0, 80.0)
    )
    for params in candidates:
        if not params.get("use_custom_patient"):
            continue
        sbp = params.get("systolic_pressure_mmhg")
        if not isinstance(sbp, (int, float)) or sbp <= 0:
            continue
        d_hi = min(d_hi_schema, PP_FACTOR * sbp)
        if d_lo_schema <= d_hi:
            params["diastolic_pressure_mmhg"] = rng.uniform(d_lo_schema, d_hi)


def _validate_pulse_pulse_pressure(params: dict) -> str | None:
    """Pulse-pressure coherence check for use_custom_patient=true.

    Pulse hard-rejects when dbp >= 0.75 * sbp (SetupPatient.cpp:519,
    "abnormally narrow"). This invariant couples systolic and diastolic
    baselines so it cannot be expressed by static per-field ``range`` arrays.
    Reject violators at sample-time so they never reach Pulse's stabilization
    step. Mirrors ``_validate_pulse_patient_bmi``.
    """
    if not params.get("use_custom_patient"):
        return None
    sbp = params.get("systolic_pressure_mmhg")
    dbp = params.get("diastolic_pressure_mmhg")
    if not (isinstance(sbp, (int, float)) and isinstance(dbp, (int, float))):
        return None
    if sbp <= 0:
        return None
    if dbp >= 0.75 * sbp:
        return (
            f"custom-patient pulse pressure too narrow: dbp/sbp={dbp/sbp:.3f} "
            f">= 0.75 (sbp={sbp}, dbp={dbp})"
        )
    return None


def _validate_pulse_patient_bmi(params: dict) -> str | None:
    """BMI coherence check for use_custom_patient=true.

    Pulse's adult patient validator enforces BMI ∈ [16, 30] (SetupPatient.cpp).
    This invariant couples height_cm and weight_kg so it cannot be expressed
    by static per-field ``range`` arrays. Reject incoherent (h, w) pairs at
    sample-time so they never reach Pulse's stabilization step.
    """
    if not params.get("use_custom_patient"):
        return None
    h_cm = params.get("height_cm")
    w_kg = params.get("weight_kg")
    if not (isinstance(h_cm, (int, float)) and isinstance(w_kg, (int, float))):
        return None
    if h_cm <= 0:
        return None
    bmi = w_kg / ((h_cm / 100.0) ** 2)
    if bmi < 16.0 or bmi > 30.0:
        return (
            f"custom-patient BMI={bmi:.1f} outside Pulse hard range [16, 30] "
            f"(height_cm={h_cm}, weight_kg={w_kg})"
        )
    return None


# ── mgipsim insulin-dose self-consistency (random-patient branch) ──
# When patient_names is null, the demographic_override fields are sampled
# independently of one another. body_weight ∈ [30, 200] kg, but basal_rate ∈
# [0.1, 5.0] U/h is NOT body-aware: a light patient can draw 4+ U/h of basal — a
# *sustained* insulin over-dose that drags the ExtHovorka glucose ODE into severe
# hypoglycemia / below zero (the model has no glucose floor). We re-couple
# basal_rate to body_weight using a ceiling fit from the 20 preset ExtHovorka
# Patient_*.json demographics + a forward-sim sweep on this engine:
#   preset basal / body_weight ∈ [0.006, 0.033] U/h/kg (mean 0.0147)
# A 40-candidate forward-sim sweep on this engine shows basal/kg is the clean,
# dominant predictor of the daily glucose minimum (sustained basal, unlike the
# transient meal bolus, sets the floor):
#   basal/kg ≤ 0.016 -> min BG ≥ 70 (safe);  basal/kg ~0.016-0.018 -> realistic
#   hypoglycemia (min ~40-70);  basal/kg > 0.020 -> reliably crashes toward 0.
# The cap is deliberately set at 0.020 (a bit above the safe-only boundary, still
# well under the preset max 0.033) so that the hypoglycemia regime is REPRESENTED
# in the data rather than sanitized away — trajectories that crash below the
# Stage-8 floor are caught there, but those that settle into realistic hypo are
# delivered. carb_insulin_ratio is already sampled within the safe preset band
# [14, 24.5], so it is left untouched. Bolus (carb) over-dose is *transient* (it
# recovers) and already bounded by the carb-range schema; it is handled by the
# coarse validator backstop below + the Stage-8 output check, not by clipping carbs.
_MGIPSIM_BASAL_PER_KG_CAP = 0.020     # U/h/kg ceiling — re-couple basal to weight
_MGIPSIM_BASAL_PER_KG_INJECT = 0.014  # ~preset-mean, used only if basal_rate absent
_MGIPSIM_SCHEMA_BASAL_MIN = 0.1       # basal_rate schema floor
_MGIPSIM_ICR_RANGE = (14.0, 24.5)
_MGIPSIM_TDD_PER_KG_MAX = 1.3  # coarse worst-case over-dose backstop (U/kg/day)
_MGIPSIM_MAIN_MEALS = ("breakfast", "lunch", "dinner")
_MGIPSIM_SNACK_MEALS = ("am_snack", "pm_snack")
# Engine random-branch defaults (VirtualPatient.generate_demographic_info except
# branch) — used by the validator to reflect what the engine WILL apply when a
# field is somehow unset.
_MGIPSIM_ENGINE_DEFAULT_ICR = 12.239
_MGIPSIM_ENGINE_DEFAULT_BASAL_RATE = 1.7


def _mgipsim_worst_case_tdd(params: dict, icr: float, basal_rate: float) -> float:
    """Worst-case total daily insulin dose (U) for a candidate.

    Bolus uses the UPPER bound of each meal's carb range because the engine
    draws the realized carb amount uniformly within the range at simulate-time
    (generate_carb_signal.generate_carb_magnitudes_singlescale) — the agent only
    sees the range here, so we budget against the worst case it could draw.
    Basal is the U/h infusion rate over 24 h (generate_basal_insulin consumes
    demographic_info.basal, i.e. the basal_rate param).
    """
    bolus_mult = params.get("bolus_multiplier", 1.0) or 1.0
    basal_mult = params.get("basal_multiplier", 1.0) or 1.0
    daily_basal = basal_rate * 24.0 * basal_mult
    daily_bolus = 0.0
    for meal in _MGIPSIM_MAIN_MEALS + _MGIPSIM_SNACK_MEALS:
        rng_ = params.get(f"{meal}_carb_range")
        if isinstance(rng_, (list, tuple)) and len(rng_) == 2:
            daily_bolus += float(rng_[1]) / icr
    daily_bolus *= bolus_mult
    return daily_basal + daily_bolus


def _enforce_mgipsim_dose_band(
    candidates: list[dict],
    schema,
    *,
    rng: random.Random,
) -> None:
    """For random-patient (``patient_names`` null) candidates, re-couple the basal
    insulin rate to the sampled ``body_weight``.

    Mirrors ``_enforce_pulse_bmi_band`` (which redraws weight conditional on
    height): ``basal_rate``'s schema range [0.1, 5.0] U/h is not body-aware, so
    independent sampling routinely produces a basal rate far out of proportion to
    a light ``body_weight`` — a sustained over-dose that drives glucose into
    severe hypoglycemia / negative territory. Cap ``basal_rate`` at
    ``body_weight * _MGIPSIM_BASAL_PER_KG_CAP``; lower draws are kept to preserve
    sampler diversity (and scenario hypo/hyper intent is still expressed via
    ``basal_multiplier``). ``carb_insulin_ratio`` is left as sampled — it is
    already drawn within the safe preset band [14, 24.5]. Carbs are NOT clipped
    here: bolus over-dose is transient and schema-bounded, so it is left to the
    validator backstop + the Stage-8 output check. Skipped on the preset-patient
    path. ``schema`` is accepted for signature parity with the other enforcers.
    """
    for params in candidates:
        if params.get("patient_names"):  # preset-patient path: respect loaded demographics
            continue
        bw = params.get("body_weight")
        if not isinstance(bw, (int, float)) or bw <= 0:
            continue
        # carb_insulin_ratio (always_set) is sampled within the safe preset range
        # [14, 24.5]; only fill if somehow absent.
        if not isinstance(params.get("carb_insulin_ratio"), (int, float)):
            params["carb_insulin_ratio"] = rng.uniform(*_MGIPSIM_ICR_RANGE)
        # Re-couple basal_rate to body weight: cap at the body-scaled ceiling.
        # Cap at the body-scaled ceiling, but never leave the schema range (the
        # hard-coded floor 0.1 predates the current [0.5, 1.5] U/h range).
        spec = schema.parameters.get("basal_rate") if schema is not None else None
        floor, ceil = (spec.range if (spec is not None and spec.range) else (_MGIPSIM_SCHEMA_BASAL_MIN, None))
        basal_cap = max(bw * _MGIPSIM_BASAL_PER_KG_CAP, floor)
        if ceil is not None:
            basal_cap = min(basal_cap, ceil)
        br = params.get("basal_rate")
        if isinstance(br, (int, float)):
            params["basal_rate"] = max(min(br, basal_cap), floor)
        else:
            params["basal_rate"] = max(min(bw * _MGIPSIM_BASAL_PER_KG_INJECT, basal_cap), floor)


def _validate_mgipsim_dose(params: dict) -> str | None:
    """Insulin over-dose backstop for random-patient (``patient_names`` null)
    candidates. Mirrors ``_validate_pulse_patient_bmi``.

    Computes worst-case total daily insulin dose (using each meal's carb upper
    bound and the effective ICR/basal the engine will apply) and rejects when
    it exceeds ``_MGIPSIM_TDD_PER_KG_MAX`` U/kg/day — the over-dosing regime that
    drives the ExtHovorka glucose ODE below zero. Catches candidates the enforce
    step could not fix (e.g. basal alone over budget) or that arrived with
    pre-specified out-of-band demographics. Under-dosing (hyperglycemia) is a
    legitimate scenario and is NOT rejected.
    """
    if params.get("patient_names"):
        return None
    bw = params.get("body_weight")
    if not isinstance(bw, (int, float)) or bw <= 0:
        return None
    icr = params.get("carb_insulin_ratio")
    icr = icr if isinstance(icr, (int, float)) and icr > 0 else _MGIPSIM_ENGINE_DEFAULT_ICR
    basal_rate = params.get("basal_rate")
    basal_rate = (
        basal_rate if isinstance(basal_rate, (int, float)) and basal_rate > 0
        else _MGIPSIM_ENGINE_DEFAULT_BASAL_RATE
    )
    tdd = _mgipsim_worst_case_tdd(params, icr, basal_rate)
    ratio = tdd / bw
    # Small margin so the enforce step's own clip (which targets exactly the cap)
    # is not re-flagged by floating-point rounding.
    if ratio > _MGIPSIM_TDD_PER_KG_MAX * 1.02:
        return (
            f"mgipsim insulin over-dose: worst-case TDD/BW={ratio:.2f} > "
            f"{_MGIPSIM_TDD_PER_KG_MAX} U/kg/day (ICR={icr:.1f}, basal_rate={basal_rate:.2f}, "
            f"body_weight={bw})"
        )
    return None


# ── mgipsim demographic joint sampler (fit to preset ExtHovorka patients) ──
# The 9 demographic_info fields in the 20 shipped Patient_*.json are mutually
# consistent: each preset is a coherent virtual patient (basal scaled to weight,
# ISF/ICR in clinical proportion, HbA1c well-controlled, waist matched to body
# size). The mechanical sampler instead draws each field INDEPENDENTLY over its
# (much wider) PARAMETERS range, producing physiologically incoherent patients —
# e.g. a 63 kg / 167 cm adult with a 57 cm waist and HbA1c 13.9 — which, fed to the
# HCL0 MPC, drive runaway hypoglycemia. We replace the independent draws on the
# random-patient branch with draws from a joint distribution FIT TO the 20 presets:
# a multivariate normal in log space (all 9 fields are strictly positive) with
# diagonal shrinkage (n=20, p=9 → regularize the 36 off-diagonal correlations that
# would otherwise be overfit). body_weight, when already chosen (bank/narrative),
# is preserved and the other 8 fields are drawn CONDITIONAL on it; otherwise the
# full 9-vector is drawn. Outputs are clipped to the preset per-field [min, max] so
# synthesized patients never leave the observed real support ("真实可信" — faithful
# to the presets). The existing _enforce_mgipsim_dose_band / _validate_mgipsim_dose
# remain downstream as cheap safety backstops.
_MGIPSIM_PRESET_DIR = (
    Path(__file__).resolve().parents[3]
    / "engines/mgipsim/pymgipsim/VirtualPatient/Models/T1DM/ExtHovorka/Patients"
)
# (preset demographic_info key, candidate-param key). body_weight FIRST — it is the
# conditioning variable for the conditional-Gaussian path.
_MGIPSIM_DEMO_FIELDS = (
    ("body_weight", "body_weight"),
    ("basal", "basal_rate"),
    ("height", "height"),
    ("total_daily_basal", "total_daily_basal"),
    ("carb_insulin_ratio", "carb_insulin_ratio"),
    ("resting_heart_rate", "resting_heart_rate"),
    ("correction_bolus", "correction_bolus"),
    ("HbA1c", "HbA1c"),
    ("waist_size", "waist_size"),
)
_MGIPSIM_DEMO_SHRINKAGE = 0.15  # diagonal-shrinkage weight on the log-space covariance
# The presets are all normal-renal, well-controlled patients; the faithful default
# is normal kidney function (renal_function drives the eGFR range that scales insulin
# clearance — impaired renal function compounds hypoglycemia).
_MGIPSIM_PRESET_RENAL_FUNCTION = 1


@functools.lru_cache(maxsize=1)
def _fit_mgipsim_demographic_joint():
    """Fit a log-space multivariate normal to the preset ExtHovorka patients.

    Returns ``(mu, cov, lo, hi)`` where ``mu``/``cov`` are in log space over
    ``_MGIPSIM_DEMO_FIELDS`` order and ``lo``/``hi`` are the preset per-field
    [min, max] in LINEAR space (used to clip synthesized outputs). Returns ``None``
    when numpy is missing, the preset directory is absent, or fewer than 5 usable
    patients are found — callers then fall back to the independent-sample values
    (still capped by ``_enforce_mgipsim_dose_band``). Cached: the fit is computed
    once per process.
    """
    try:
        import numpy as np
    except Exception:
        return None
    if not _MGIPSIM_PRESET_DIR.is_dir():
        return None
    rows: list[list[float]] = []
    for fp in sorted(_MGIPSIM_PRESET_DIR.glob("Patient_*.json")):
        try:
            demo = json.loads(fp.read_text())["demographic_info"]
            row = [float(demo[k]) for k, _ in _MGIPSIM_DEMO_FIELDS]
        except Exception:
            continue
        if all(v > 0 for v in row):  # log-transform requires strict positivity
            rows.append(row)
    if len(rows) < 5:
        return None
    X = np.asarray(rows, dtype=float)
    lo = X.min(axis=0)
    hi = X.max(axis=0)
    log_x = np.log(X)
    mu = log_x.mean(axis=0)
    cov = np.cov(log_x, rowvar=False)
    # Diagonal shrinkage: keep the marginal variances, damp the correlations that a
    # 20-sample covariance over-fits. Also guarantees a positive-definite matrix.
    a = _MGIPSIM_DEMO_SHRINKAGE
    cov = (1.0 - a) * cov + a * np.diag(np.diag(cov))
    return mu, cov, lo, hi


def _synthesize_mgipsim_demographics(
    candidates: list[dict],
    *,
    rng: random.Random,
    schema=None,
    max_redraws: int = 20,
) -> None:
    """Replace the independently-sampled demographics with draws from the preset-fit
    joint (see :func:`_fit_mgipsim_demographic_joint`) on the random-patient branch.

    For each ``patient_names``-null candidate: preserve ``body_weight`` if present
    and draw the other 8 fields CONDITIONAL on it (conditional Gaussian); otherwise
    draw the full 9-vector and set ``body_weight`` too. Drawn values are exp-ed back
    from log space and clipped to the preset per-field range so no synthesized patient
    leaves the observed real support. ``renal_function`` is pinned to normal (the
    presets carry no renal impairment). Preset-patient candidates are left untouched.
    No-op (leaving the mechanically-sampled values for the dose-band step) when the
    fit is unavailable.
    """
    fit = _fit_mgipsim_demographic_joint()
    if fit is None:
        return
    import numpy as np

    mu, cov, lo, hi = fit
    # The preset patients' support is not the schema's: presets have
    # total_daily_basal 6.5–35 U while PARAMETERS.json allows [15, 80],
    # HbA1c 5.7–7.6 % vs [6.5, 15], basal 0.39–2.0 vs [0.5, 1.5] U/h.
    # Clipping to the preset support alone produced values that
    # engine.validate_params then rejected (half of a batch, more with an
    # empty bank). Bound every field by the INTERSECTION of preset support
    # and schema range, and redraw rather than clip so the joint shape
    # survives.
    lo, hi = np.array(lo, dtype=float), np.array(hi, dtype=float)
    if schema is not None:
        for i, (_, pkey) in enumerate(_MGIPSIM_DEMO_FIELDS):
            spec = schema.parameters.get(pkey)
            if spec is not None and spec.range is not None:
                lo[i] = max(lo[i], spec.range[0])
                hi[i] = min(hi[i], spec.range[1])
                if lo[i] > hi[i]:  # disjoint: schema wins
                    logger.warning("mgipsim synthesis: preset support and schema range are "
                                   "disjoint for %s; using the schema range", pkey)
                    lo[i], hi[i] = spec.range
    gen = np.random.default_rng(rng.getrandbits(64))
    bw_lo, bw_hi = float(lo[0]), float(hi[0])
    mu_a, cov_aa, cov_ba = mu[0], cov[0, 0], cov[1:, 0]
    # The conditional covariance does not depend on the conditioning value, so it is
    # the same for every weight-conditioned candidate — compute it once.
    cond_cov = cov[1:, 1:] - np.outer(cov_ba, cov_ba) / cov_aa

    def draw(m, c, lo_v, hi_v):
        """Redraw until inside the bounds (truncation); clip as a last resort."""
        v = None
        for _ in range(max_redraws):
            v = np.exp(gen.multivariate_normal(m, c))
            if np.all(v >= lo_v) and np.all(v <= hi_v):
                return v
        return np.clip(v, lo_v, hi_v)

    for params in candidates:
        if params.get("patient_names"):  # preset path: respect loaded demographics
            continue
        bw = params.get("body_weight")
        try:
            if isinstance(bw, (int, float)) and bw > 0:
                # Condition the other 8 fields on the chosen weight. Clip the predictor
                # to preset support so an out-of-range weight can't extrapolate the fit.
                xa = np.log(min(max(float(bw), bw_lo), bw_hi))
                cond_mu = mu[1:] + cov_ba * (xa - mu_a) / cov_aa
                vals = draw(cond_mu, cond_cov, lo[1:], hi[1:])
                for j, (_, pkey) in enumerate(_MGIPSIM_DEMO_FIELDS[1:]):
                    params[pkey] = float(vals[j])
            else:
                vals = draw(mu, cov, lo, hi)
                for i, (_, pkey) in enumerate(_MGIPSIM_DEMO_FIELDS):
                    params[pkey] = float(vals[i])
        except Exception as exc:  # singular draw / numerical issue — keep sampled vals
            logger.debug("mgipsim demographic synthesis skipped a candidate: %s", exc)
            continue
        params["renal_function"] = _MGIPSIM_PRESET_RENAL_FUNCTION


def _validate_pulse_item(
    entry, allowed_types: set, per_type_fields: dict, shared_fields: set
) -> str | None:
    """Return an error message string if the entry is invalid, else None."""
    if not isinstance(entry, dict):
        return f"not a dict: {type(entry).__name__}"
    t = entry.get("type")
    if allowed_types and t not in allowed_types:
        return f"type {t!r} not in allowed set"
    # Validate per-type fields if the schema defines them.
    type_fields = per_type_fields.get(t, {}) if isinstance(per_type_fields, dict) else {}
    allowed_keys = set(type_fields.keys()) | shared_fields | {"type"}
    for k in entry.keys():
        if k not in allowed_keys:
            return f"type={t!r} has unknown field {k!r} (allowed: {sorted(allowed_keys)})"
    return None


def _apply_poses_durations_pool(
    candidates: list[dict],
    pool: list[dict],
    *,
    seed: int | None,
) -> None:
    """Overwrite each candidate's poses/durations from a bank-provided pair."""
    rng = random.Random(seed)
    valid_entries = [
        e for e in pool
        if isinstance(e, dict)
        and isinstance(e.get("poses"), list)
        and isinstance(e.get("durations"), list)
        and len(e["durations"]) == max(0, len(e["poses"]) - 1)
    ]
    if not valid_entries:
        return
    for cand in candidates:
        entry = rng.choice(valid_entries)
        cand["poses"] = list(entry["poses"])
        cand["durations"] = list(entry["durations"])


def _apply_placement_perturbation_pool(
    candidates: list[dict],
    pool: list[dict],
    *,
    seed: int | None,
) -> None:
    """Overwrite placement_perturbation_m/_deg from a co-generated bank pair.

    Independent leaf sampling decouples translational and angular drift, but
    physically the same fitting event causes both — sloppy strap means both
    rp and ro deviate by matching magnitude tiers. bank_synth ships pairs
    {m, deg} aligned by tier; this helper draws ONE pair per candidate and
    writes both fields, preserving the coupling.
    """
    rng = random.Random(seed)
    valid_entries = [
        e for e in pool
        if isinstance(e, dict)
        and isinstance(e.get("m"), (int, float))
        and isinstance(e.get("deg"), (int, float))
    ]
    if not valid_entries:
        return
    for cand in candidates:
        entry = rng.choice(valid_entries)
        cand["placement_perturbation_m"] = float(entry["m"])
        cand["placement_perturbation_deg"] = float(entry["deg"])
