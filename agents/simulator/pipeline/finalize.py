"""Stage 7 — finalize (critic ⇄ reviser loop + narrator + post-revise dedup).

For each Stage-6 survivor, runs a critic ⇄ reviser cycle up to
``batch.max_revisions`` rounds, then the narrator, then a post-revise
dedup gate that checks the finalized params against history + already
finalized survivor hashes.

Concurrency is capped via ``asyncio.Semaphore(batch.finalize_concurrency)``
because each candidate's critic + reviser + narrator chain is ~3-5 LLM
calls and we don't want to burn rate limits on a N=10 batch.
"""

from __future__ import annotations

import asyncio
import logging

from agents.simulator.blackboard import BatchBlackboard, Candidate
from agents.simulator.deps import AgentDeps
from agents.simulator.pipeline.prune import (
    check_post_revise_collision,
    load_history_hashes,
)
from agents.simulator.sampling.hash import params_hash
from agents.simulator.sub_agents.critic import CriticAgent
from agents.simulator.sub_agents.narrator import NarratorAgent
from agents.simulator.sub_agents.reviser import ReviserAgent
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


async def run_finalize(deps: AgentDeps, bb: BatchBlackboard) -> None:
    history_hashes = load_history_hashes(deps.settings.params_history_dir(bb.engine_name))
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

                for rnd in range(max_rev + 1):
                    with trace_scope(role="critic", revision_round=rnd):
                        critic = CriticAgent(
                            deps,
                            engine_name=bb.engine_name,
                            user_query=bb.user_query,
                            candidate_params=params,
                            revision_round=rnd,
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
                    cand.critic_log.append(
                        {
                            "round": rnd,
                            "verdict": verdict,
                            "reason": last_reason,
                            "suggestions": last_suggestions,
                        }
                    )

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
                        )
                        rres = await reviser.run()
                    if not rres.committed:
                        cand.status = "finalize_failed"
                        cand.error = f"reviser did not commit: {rres.error}"
                        return
                    revised = (rres.output or {}).get("revised_params")
                    if not isinstance(revised, dict) or not revised:
                        cand.status = "finalize_failed"
                        cand.error = "reviser returned empty/invalid revised_params"
                        return
                    params = revised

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
                        )
                        rres = await reviser.run()
                    revised = (rres.output or {}).get("revised_params") if rres.committed else None
                    if isinstance(revised, dict) and revised:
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

                # Narrator.
                with trace_scope(role="narrator"):
                    narrator = NarratorAgent(
                        deps,
                        engine_name=bb.engine_name,
                        user_query=bb.user_query,
                        final_params=params,
                    )
                    nres = await narrator.run()
                if nres.committed:
                    cand.narrative = str((nres.output or {}).get("narrative", ""))
                else:
                    logger.warning(
                        "narrator failed for candidate %d: %s", cand.index, nres.error
                    )
                    cand.narrative = ""

                cand.final_params = params
                cand.status = "finalized"
                async with lock:
                    survivor_hashes.add(params_hash(params))

    await asyncio.gather(*(_process(c) for c in survivors))

    bb.stats["finalize"] = {
        "survivors": len(survivors),
        "finalized": sum(1 for c in bb.candidates if c.status == "finalized"),
        "failed": sum(1 for c in bb.candidates if c.status == "finalize_failed"),
    }
    bb.record_stage("stage7_finalize")
    bb.persist()
