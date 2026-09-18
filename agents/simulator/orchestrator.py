"""8-stage orchestrator for the batch-sampler simulator.

Entry points:

* :func:`run_prime` — Stage 1-2 only (primer + memory consolidation).
  Run ONCE PER JOB (``python -m agents.simulator prime``).
* :func:`run_batch` — all stages for one batch. With ``skip_primer=True``
  Stage 2 makes no LLM call and only snapshots the compiled memory.

The blackboard is persisted after every stage for mid-flight inspection.

Failure philosophy
------------------
* Stage 2 (primer / consolidation) / Stage 3 (bank_synth) — fail-open.
  Pipeline proceeds with whatever memory / bank they did produce.
* Stage 5 (prune) — Python, deterministic. Never raises.
* Stage 6 (filter) — per-chunk fail-open; bad LLM responses pass all
  candidates forward so they can be caught by the stricter critic.
* Stage 7 (finalize) — per-candidate fail; each candidate's status goes
  to ``finalize_failed`` and the rest of the batch continues.
* Stage 7b (narrate) — optional, fail-open per chunk (empty narrative).
* Stage 8 (execute) — ``on_execute_failure`` config toggles between
  "continue + mark failed" (default) and "abort entire batch".
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from pathlib import Path

from agents.post_processor.config.schema import WebConfig

from agents.simulator.blackboard import BatchBlackboard, Candidate, new_run_id
from agents.simulator.deps import AgentDeps
from agents.simulator.pipeline.bank_synth import run_bank_synth
from agents.simulator.pipeline.execute import ExecuteRunner, run_execute_persist, start_execute_pool
from agents.simulator.pipeline.filter import run_filter_realism
from agents.simulator.pipeline.finalize import run_finalize
from agents.simulator.pipeline.narrate import run_narrate
from agents.simulator.pipeline.prime_knowledge import run_prime_knowledge
from agents.simulator.pipeline.prune import run_prune_local, start_history_preload
from agents.simulator.pipeline.resolve import run_resolve
from agents.simulator.pipeline.sample import run_sample
from agents.simulator.runs_cleanup import enforce_retention

logger = logging.getLogger(__name__)


@dataclass
class BatchOutput:
    """Top-level result handed back to the CLI / caller."""

    run_id: str
    engine_name: str
    blackboard_path: str
    n_candidates: int
    succeeded_count: int
    failed_count: int
    executed_candidates: list[Candidate]
    blackboard: BatchBlackboard


@dataclass
class PrimeOutput:
    run_id: str
    engine_name: str
    blackboard_path: str
    primer: dict
    verification: dict
    consolidation: dict
    memory_source: str
    memory_chars: int


async def run_prime(
    deps: AgentDeps,
    *,
    modality: str,
    user_query: str,
    web_config: WebConfig | None = None,
    force_consolidation: bool = False,
    source_registry=None,
) -> PrimeOutput:
    """Stages 1-2 only: prime memory + consolidate. Once per job."""
    workspace = Path(deps.workspace)
    bb = BatchBlackboard(
        run_id="prime_" + new_run_id(),
        engine_name="",
        user_query=user_query,
        modality=modality,
        workspace=workspace,
    )
    run_resolve(bb)
    bb.persist()
    await run_prime_knowledge(
        deps, bb, web_config=web_config, skip=False,
        force_consolidation=force_consolidation, source_registry=source_registry,
    )
    return PrimeOutput(
        run_id=bb.run_id,
        engine_name=bb.engine_name,
        blackboard_path=str(bb.file),
        primer=dict(bb.stats.get("primer") or {}),
        verification=dict(bb.stats.get("verification") or {}),
        consolidation=dict(bb.stats.get("consolidation") or {}),
        memory_source=bb.memory_source,
        memory_chars=len(bb.memory_snapshot),
    )


async def run_batch(
    deps: AgentDeps,
    *,
    modality: str,
    user_query: str,
    web_config: WebConfig | None = None,
    output_dir: str | None = None,
    output_format: str = "json",
    sampling_seed: int | None = None,
    skip_primer: bool = False,
    allow_unprimed: bool = False,
) -> BatchOutput:
    workspace = Path(deps.workspace)
    bb = BatchBlackboard(
        run_id=new_run_id(),
        engine_name="",
        user_query=user_query,
        modality=modality,
        workspace=workspace,
    )
    bb.persist()

    # Stage 1 — resolve (pure Python, cannot fail unless modality invalid).
    run_resolve(bb)
    bb.persist()
    logger.info("Stage 1 resolve -> engine=%s", bb.engine_name)

    # Stage 2 — prime_knowledge (LLM unless skip_primer) + memory snapshot.
    await run_prime_knowledge(
        deps, bb, web_config=web_config, skip=skip_primer, allow_unprimed=allow_unprimed
    )
    logger.info(
        "Stage 2 prime_knowledge done (skip=%s, memory %s, %d chars, %d sections)",
        skip_primer, bb.memory_source, len(bb.memory_snapshot), len(bb.memory_section_titles),
    )

    # Spawn the engine process pool now (pure-Python engines only): its
    # interpreter + engine import overlaps the LLM stages below.
    start_execute_pool(deps, bb)
    start_history_preload(deps, bb)

    # Stage 3 — bank_synth.
    await run_bank_synth(deps, bb)
    logger.info(
        "Stage 3 bank_synth done (bank_sizes=%s)", bb.stats.get("bank_synth", {})
    )

    # Stage 4 — mechanical sampling.
    run_sample(deps, bb, seed=sampling_seed)
    logger.info(
        "Stage 4 sample -> %d candidates (%d invalid)",
        len(bb.candidates),
        bb.stats.get("sample", {}).get("invalid", 0),
    )

    # Stage 5 — prune_local.
    run_prune_local(deps, bb)
    logger.info("Stage 5 prune_local -> %s", bb.stats.get("prune_local", {}))

    # Stage 6 — filter_realism.
    await run_filter_realism(deps, bb)
    logger.info("Stage 6 filter_realism -> %s", bb.stats.get("filter", {}))

    # Stage 7 (+ 8 pipelined) — finalize; without narration each candidate
    # is handed to the engine the moment it finalizes instead of waiting
    # for the whole batch. With narration on, Stage 7b must see the full
    # finalized set first, so execute stays a separate stage.
    pipelined = not deps.settings.batch.narrator_enabled
    if pipelined:
        runner = ExecuteRunner(deps, bb, output_dir=output_dir, output_format=output_format)
        bb.stats["execute_pipelined"] = True
        try:
            await run_finalize(
                deps, bb, on_finalized=runner.submit, stop_when=lambda: runner.aborted
            )
            logger.info("Stage 7 finalize -> %s", bb.stats.get("finalize", {}))
            await run_narrate(deps, bb)  # records the skipped stage for the log
        finally:
            # Whatever happened upstream, never abandon in-flight engine tasks
            # and always persist the execute stats (drain re-raises an abort).
            try:
                await runner.drain()
            finally:
                runner.record_stats()
    else:
        await run_finalize(deps, bb)
        logger.info("Stage 7 finalize -> %s", bb.stats.get("finalize", {}))
        # Stage 7b — narrate (optional).
        await run_narrate(deps, bb)
        logger.info("Stage 7b narrate -> %s", bb.stats.get("narrate", {}))
        # Stage 8 — execute + persist.
        await run_execute_persist(
            deps, bb, output_dir=output_dir, output_format=output_format
        )
    logger.info("Stage 8 execute -> %s", bb.stats.get("execute", {}))

    # Retention cleanup (may delete *this* run if retention is too low, so
    # save the path before pruning).
    deleted = enforce_retention(workspace, retention=deps.settings.runs_retention)
    if deleted:
        logger.info("Deleted %d old run directories", deleted)

    executed = [c for c in bb.candidates if c.status == "executed"]
    failed = [c for c in bb.candidates if c.status in {"execute_failed", "finalize_failed"}]
    return BatchOutput(
        run_id=bb.run_id,
        engine_name=bb.engine_name,
        blackboard_path=str(bb.file),
        n_candidates=len(bb.candidates),
        succeeded_count=len(executed),
        failed_count=len(failed),
        executed_candidates=executed,
        blackboard=bb,
    )
