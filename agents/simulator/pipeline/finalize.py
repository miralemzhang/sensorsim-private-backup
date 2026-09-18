"""Stage 7 — finalize (critic ⇄ reviser loop + post-revise dedup).

For each Stage-6 survivor, runs a critic ⇄ reviser cycle up to
``batch.max_revisions`` rounds, then a post-revise dedup gate that checks
the finalized params against history + already finalized survivor hashes.
Narration moved to the optional Stage 7b (:mod:`pipeline.narrate`).

Each critic / reviser turn is ONE LLM call: the engine schema and the
batch's domain-memory block (union of all survivors' present items, see
:mod:`pipeline.memory_block`) are injected as cached system blocks, so
a PASS-first-round candidate costs exactly one call.

Concurrency is capped via ``asyncio.Semaphore(batch.finalize_concurrency)``.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable
from typing import Any

from agents.simulator.blackboard import BatchBlackboard, Candidate
from agents.simulator.deps import AgentDeps
from agents.simulator.pipeline.prune import (
    check_post_revise_collision,
    load_history_hashes,
)
from agents.simulator.sampling.hash import params_hash
from agents.simulator.pipeline.memory_block import build_memory_block
from agents.simulator.memory.predicates import violations
from agents.simulator.pipeline.prune import load_batch_constraints
from agents.simulator.pipeline.rule_check import CRITIC_MAY_FAIL_ON, RuleIndex
from agents.simulator.sub_agents.critic import CriticAgent, schema_system_block
from agents.simulator.sub_agents.reviser import ReviserAgent, apply_patch
from agents.simulator.tracing import trace_scope

logger = logging.getLogger(__name__)


def _pre_flight_engine_check(engine_name: str, params: dict) -> str | None:
    """Engine-specific deep pre-flight validation (beyond PARAMETERS.json).

    Returns an error message string if the params would fail at engine.simulate
    for reasons not covered by ``engine.validate_params``; returns ``None`` if
    the candidate is clear to execute.
    """
    if engine_name == "virtualhome":
        try:
            from engines.virtualhome.script_grammar import (
                known_class_names_for_params,
                validate_script,
            )
        except Exception:
            return None
        script = params.get("script")
        if not isinstance(script, list):
            return None
        whitelist = known_class_names_for_params(params)
        problems = validate_script(script, known_class_names=whitelist)
        if problems:
            return "script " + "; ".join(problems[:3])
    elif engine_name == "pulse":
        # Nested type / per-type fields on conditions / timed_actions are
        # NOT checked by engine.validate_params (they live inside
        # item_schema). Reviser-introduced long-form type names
        # ('ChronicObstructivePulmonaryDisease') or invented field names
        # ('arrhythmia_type' instead of 'rhythm') slip through otherwise.
        from agents.simulator.pipeline.sample import _validate_pulse_item
        from agents.simulator.sampling.schema import load_engine_schema
        schema = load_engine_schema("pulse")
        for pname in ("conditions", "timed_actions"):
            entries = params.get(pname)
            if not isinstance(entries, list):
                continue
            spec = schema.parameters.get(pname)
            if spec is None:
                continue
            type_spec = spec.item_schema.get("type", {})
            allowed = set(type_spec.get("options") or []) if isinstance(type_spec, dict) else set()
            per_type_fields = spec.item_schema.get("_per_type_fields") or {}
            shared_fields = {k for k in spec.item_schema if not k.startswith("_")}
            for i, entry in enumerate(entries):
                reason = _validate_pulse_item(entry, allowed, per_type_fields, shared_fields)
                if reason is not None:
                    return f"{pname}[{i}]: {reason}"
        from agents.simulator.pipeline.sample import (
            _validate_pulse_patient_bmi,
            _validate_pulse_pulse_pressure,
        )
        bmi_msg = _validate_pulse_patient_bmi(params)
        if bmi_msg is not None:
            return bmi_msg
        pp_msg = _validate_pulse_pulse_pressure(params)
        if pp_msg is not None:
            return pp_msg
    return None


async def run_finalize(
    deps: AgentDeps,
    bb: BatchBlackboard,
    *,
    on_finalized: "Callable[[Candidate], Any] | None" = None,
    stop_when: "Callable[[], bool] | None" = None,
) -> None:
    """Critic ⇄ reviser per survivor.

    ``on_finalized(cand)`` (sync, non-blocking) is invoked the moment a
    candidate reaches ``finalized`` — the orchestrator uses it to hand the
    candidate straight to the ExecuteRunner (candidate-level pipelining).
    ``stop_when()`` is polled before every LLM turn; when it returns True
    (e.g. the runner aborted) remaining candidates are marked
    ``finalize_failed`` without spending calls.
    """
    # Refresh through the incremental index (cheap: only records written
    # since Stage 5 are parsed — e.g. by sibling workers) and union with the
    # Stage-5 snapshot so the post-revise gate never sees less than prune did.
    history_hashes = set(bb.history_hashes or ())
    history_hashes |= load_history_hashes(deps.settings.params_history_dir(bb.engine_name))
    survivor_hashes: set[str] = set()
    lock = asyncio.Lock()

    try:
        from engines import EngineRegistry
        engine = EngineRegistry.get(bb.engine_name)
    except Exception as exc:
        logger.warning("finalize: engine %s unavailable for validation: %s", bb.engine_name, exc)
        engine = None

    semaphore = asyncio.Semaphore(max(1, deps.settings.batch.finalize_concurrency))
    max_rev = max(0, deps.settings.batch.max_revisions)
    resample_on_collision = deps.settings.batch.resample_on_collision

    survivors = [c for c in bb.candidates if c.status == "filter_passed"]
    counts = {"finalized": 0, "failed": 0, "stopped": 0, "downgraded": 0, "constraint_failed": 0, "advisory_revised": 0}
    constraint_rules = load_batch_constraints(deps, bb.engine_name, user_query=bb.user_query)
    # SOFT predicates (sourced norms): violations are handed to the reviser
    # before the critic runs, deterministically, instead of being left for
    # the LLM stages to notice (and mis-cite).
    advisory_rules = load_batch_constraints(deps, bb.engine_name, tags=("SOFT",), user_query=bb.user_query)
    memory_block, memory_stats = build_memory_block(
        deps, bb, (c.sampled_params for c in survivors)
    )
    rules = RuleIndex.build(schema_block=schema_system_block(bb.engine_name), memory_block=memory_block)
    # Parameter names the reviser's patch may touch (None = no schema -> unchecked).
    known_params: set[str] | None = None
    schema = None
    try:
        from agents.simulator.sampling.schema import load_engine_schema
        schema = load_engine_schema(bb.engine_name)
        known_params = set(schema.parameters)
    except Exception:
        pass

    async def _process(cand: Candidate) -> None:
        async with semaphore:
            with trace_scope(
                candidate_index=cand.index,
                candidate_hash=params_hash(cand.sampled_params),
                stage="finalize",
            ):
                params = dict(cand.sampled_params)
                verdict: str = "REVISE"
                last_reason: str = ""
                last_suggestions: list[str] = []

                # Up to two deterministic advisory rounds: the reviser gets the
                # predicate AND its evaluated operands, so the fix is a matter of
                # reading numbers, not doing arithmetic.
                for adv_round in range(2):
                    advisory_broken = violations(advisory_rules, params, explained=True) if advisory_rules else []
                    if not advisory_broken or max_rev <= 0 or (stop_when is not None and stop_when()):
                        break
                    reason = ("Sourced physiological norms (SOFT constraints, evaluated in Python on this "
                              "candidate) are violated: " + " | ".join(advisory_broken))
                    with trace_scope(role="reviser", revision_round=-1 - adv_round):
                        reviser = ReviserAgent(
                            deps,
                            engine_name=bb.engine_name,
                            user_query=bb.user_query,
                            candidate_params=params,
                            critic_reason=reason,
                            critic_suggestions=[
                                "Change the fewest parameters so that EVERY listed predicate holds, using the "
                                "evaluated numbers shown (schema units, stay inside each parameter's range); "
                                "if one parameter cannot reach the band inside its range, change the other "
                                "parameter of the predicate instead; keep the scenario's intent."
                            ] + (["Your previous patch did not satisfy the predicate; re-read the evaluated numbers."]
                                 if adv_round else []),
                            memory_block=memory_block,
                        )
                        rres = await reviser.run()
                    entry: dict[str, Any] = {"round": -1 - adv_round, "verdict": "ADVISORY_REVISE", "reason": reason[:600],
                                             "violations": advisory_broken}
                    revised = apply_patch(params, rres.output, known_params=known_params, schema=schema)[0] if rres.committed else None
                    if revised is not None:
                        entry["patched"] = sorted(k for k in set(revised) | set(params) if revised.get(k) != params.get(k))
                        entry["remaining"] = violations(advisory_rules, revised)
                        params = revised
                        counts["advisory_revised"] += 1
                        cand.critic_log.append(entry)
                        if not entry["remaining"]:
                            break
                    else:
                        entry["error"] = rres.error or "reviser patch could not be applied"
                        cand.critic_log.append(entry)
                        break

                for rnd in range(max_rev + 1):
                    if stop_when is not None and stop_when():
                        cand.status = "finalize_failed"
                        cand.error = "batch aborted before this candidate was judged"
                        counts["stopped"] += 1
                        return
                    with trace_scope(role="critic", revision_round=rnd):
                        critic = CriticAgent(
                            deps,
                            engine_name=bb.engine_name,
                            user_query=bb.user_query,
                            candidate_params=params,
                            revision_round=rnd,
                            memory_block=memory_block,
                        )
                        cres = await critic.run()
                    if not cres.committed:
                        cand.status = "finalize_failed"
                        cand.error = f"critic did not commit: {cres.error}"
                        return
                    crit = cres.output or {}
                    verdict = str(crit.get("verdict", "FAIL")).upper()
                    last_reason = str(crit.get("reason", ""))
                    last_suggestions = list(crit.get("suggestions") or [])
                    entry = {
                        "round": rnd,
                        "verdict": verdict,
                        "reason": last_reason,
                        "suggestions": last_suggestions,
                    }
                    if verdict in ("REVISE", "FAIL"):
                        kind = rules.classify(crit.get("rule"))
                        entry["rule"] = str(crit.get("rule", ""))[:200]
                        entry["rule_kind"] = kind
                        if kind not in CRITIC_MAY_FAIL_ON:
                            # Not grounded in a HARD rule / the schema: no penalty.
                            entry["downgraded_from"] = verdict
                            verdict = "PASS"
                            entry["verdict"] = "PASS"
                            counts["downgraded"] += 1
                    cand.critic_log.append(entry)

                    if verdict == "PASS":
                        break
                    if verdict == "FAIL":
                        cand.status = "finalize_failed"
                        cand.error = f"critic FAIL: {last_reason}"
                        return
                    # verdict == REVISE; reviser run (if we have budget).
                    if rnd == max_rev:
                        cand.status = "finalize_failed"
                        cand.error = f"max_revisions exhausted (last: {last_reason})"
                        return
                    with trace_scope(role="reviser", revision_round=rnd):
                        reviser = ReviserAgent(
                            deps,
                            engine_name=bb.engine_name,
                            user_query=bb.user_query,
                            candidate_params=params,
                            critic_reason=last_reason,
                            critic_suggestions=last_suggestions,
                            memory_block=memory_block,
                        )
                        rres = await reviser.run()
                    if not rres.committed:
                        cand.status = "finalize_failed"
                        cand.error = f"reviser did not commit: {rres.error}"
                        return
                    revised, perr = apply_patch(params, rres.output, known_params=known_params, schema=schema)
                    if revised is None:
                        cand.status = "finalize_failed"
                        cand.error = f"reviser: {perr}"
                        return
                    params = revised

                # Executable memory constraints, re-checked after every patch: the
                # reviser saw them in the memory block but Python has the last word.
                if constraint_rules and params is not cand.sampled_params:
                    broken = violations(constraint_rules, params)
                    if broken:
                        cand.status = "finalize_failed"
                        cand.error = "post-revise constraint: " + " | ".join(broken)
                        counts["constraint_failed"] += 1
                        return

                # Schema-level post-critic validation — catches reviser-introduced
                # values that violate range/options (e.g. 'pir' in
                # enabled_sensor_types) before we spend minutes on engine.simulate.
                if engine is not None:
                    try:
                        engine.validate_params(params)
                    except Exception as exc:
                        cand.status = "finalize_failed"
                        cand.error = f"post-revise validate_params: {exc}"
                        return

                # Engine-specific deep pre-flight check (script grammars,
                # graph consistency, etc. that are NOT in PARAMETERS.json but
                # would crash engine.simulate anyway).
                deep_error = _pre_flight_engine_check(bb.engine_name, params)
                if deep_error:
                    cand.status = "finalize_failed"
                    cand.error = f"pre-flight: {deep_error}"
                    return

                # Post-revise dedup gate.
                async with lock:
                    local_survivors = set(survivor_hashes)
                collision, reason = check_post_revise_collision(
                    params,
                    history_hashes=history_hashes,
                    survivor_hashes=local_survivors,
                )
                if collision and resample_on_collision:
                    with trace_scope(role="reviser_collision_retry"):
                        reviser = ReviserAgent(
                            deps,
                            engine_name=bb.engine_name,
                            user_query=bb.user_query,
                            candidate_params=params,
                            critic_reason=f"Post-revise collision: {reason}",
                            critic_suggestions=[
                                f"Make the params distinct from prior runs ({reason})."
                            ],
                            memory_block=memory_block,
                        )
                        rres = await reviser.run()
                    revised = apply_patch(params, rres.output, known_params=known_params, schema=schema)[0] if rres.committed else None
                    if revised is not None:
                        params = revised
                        collision, reason = check_post_revise_collision(
                            params,
                            history_hashes=history_hashes,
                            survivor_hashes=local_survivors,
                        )
                if collision:
                    cand.status = "finalize_failed"
                    cand.error = f"post-revise collision ({reason})"
                    return

                cand.final_params = params
                cand.status = "finalized"
                counts["finalized"] += 1
                async with lock:
                    survivor_hashes.add(params_hash(params))
                if on_finalized is not None:
                    on_finalized(cand)

    # Warm the prompt cache with the first candidate alone (see filter.py),
    # then fan out under the semaphore.
    if survivors:
        await _process(survivors[0])
    await asyncio.gather(*(_process(c) for c in survivors[1:]))

    # Counted locally: in pipelined mode a finalized candidate may already be
    # "executed" by the time the loop ends.
    bb.stats["finalize"] = {
        "survivors": len(survivors),
        "finalized": counts["finalized"],
        "failed": sum(1 for c in survivors if c.status == "finalize_failed"),
        "stopped_by_abort": counts["stopped"],
        "verdicts_downgraded": counts["downgraded"],
        "constraint_failed": counts["constraint_failed"],
        "constraints_enforced": len(constraint_rules),
        "advisory_constraints": len(advisory_rules),
        "advisory_revised": counts["advisory_revised"],
        "memory_block": memory_stats,
    }
    bb.record_stage("stage7_finalize")
    bb.persist()
