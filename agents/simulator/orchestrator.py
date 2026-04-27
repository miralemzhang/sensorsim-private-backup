"""8-stage orchestrator for the batch-sampler simulator.

Entry point :func:`run_batch` takes a resolved :class:`AgentDeps` +
user query and drives all 8 stages to completion, persisting the
blackboard after every stage for mid-flight inspection.

Failure philosophy
------------------
* Stage 2 (primer) / Stage 3 (bank_synth) — fail-open. Pipeline proceeds
  with whatever memory / bank they did produce.
* Stage 5 (prune) — Python, deterministic. Never raises.
* Stage 6 (filter) — per-chunk fail-open; bad LLM responses pass all
  candidates forward so they can be caught by the stricter critic.
* Stage 7 (finalize) — per-candidate fail; each candidate's status goes
  to ``finalize_failed`` and the rest of the batch continues.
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
from agents.simulator.pipeline.execute import run_execute_persist
from agents.simulator.pipeline.filter import run_filter_realism
from agents.simulator.pipeline.finalize import run_finalize
from agents.simulator.pipeline.prime_knowledge import run_prime_knowledge
from agents.simulator.pipeline.prune import run_prune_local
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


async def run_batch(
    deps: AgentDeps,
    *,
    modality: str,
    channels: list[str] | None,
    user_query: str,
    web_config: WebConfig | None = None,
    output_dir: str | None = None,
    output_format: str = "json",
    sampling_seed: int | None = None,
) -> BatchOutput:
    workspace = Path(deps.workspace)
    bb = BatchBlackboard(
        run_id=new_run_id(),
        engine_name="",
        user_query=user_query,
        modality=modality,
        channels=list(channels) if channels else None,
        workspace=workspace,
    )
    bb.persist()

    # Stage 1 — resolve (pure Python, cannot fail unless modality invalid).
    run_resolve(bb)
    bb.persist()
    logger.info("Stage 1 resolve -> engine=%s", bb.engine_name)

    # Stage 2 — prime_knowledge.
    await run_prime_knowledge(deps, bb, web_config=web_config)
    logger.info(
        "Stage 2 prime_knowledge done (memory %d chars)", len(bb.memory_snapshot)
    )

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

    # Stage 7 — finalize.
    await run_finalize(deps, bb)
    logger.info("Stage 7 finalize -> %s", bb.stats.get("finalize", {}))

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
