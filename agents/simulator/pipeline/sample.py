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

import logging
import random
import re

from agents.simulator.blackboard import BatchBlackboard, Candidate
from agents.simulator.deps import AgentDeps
from agents.simulator.sampling.constraints import build_dependency_graph
from agents.simulator.sampling.samplers import SamplingPlan, sample_candidates
from agents.simulator.sampling.schema import load_engine_schema

logger = logging.getLogger(__name__)


def run_sample(deps: AgentDeps, bb: BatchBlackboard, *, seed: int | None = None) -> None:
    schema = load_engine_schema(bb.engine_name)
    graph = build_dependency_graph(schema)

    # Detach engine-specific compound bank keys before they reach the sampler.
    bank = dict(bb.param_bank)
    poses_durations_pool = bank.pop("poses_and_durations", None)
    placement_perturbation_pool = bank.pop("placement_perturbation_pair", None)

    # Engine-specific bank sanitation (drop invalid bank entries up front so
    # the sampler doesn't propagate them into N candidates).
    if bb.engine_name == "virtualhome":
        _sanitize_virtualhome_bank(bank)
    elif bb.engine_name == "pulse":
        _sanitize_pulse_bank(bank, schema)

    plan = SamplingPlan(
        n_candidates=deps.settings.batch.n_candidates,
        param_bank=bank,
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
        bb.candidates.append(
            Candidate(
                index=i,
                sampled_params=params,
                status=status,
                prune_reason=prune_reason,
            )
        )

    bb.stats["sample"] = {
        "n_candidates": len(bb.candidates),
        "invalid": sum(1 for c in bb.candidates if c.status == "invalid"),
    }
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
