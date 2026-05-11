"""Stage 6 — filter_realism.

Partitions surviving candidates into chunks of ``filter_chunk_size`` and
dispatches one :class:`FilterAgent` per chunk in parallel via
``asyncio.gather``. Per-chunk failures fail-open (remaining candidates
stay marked ``sampled`` so they still advance to finalize).

Why fail-open
-------------
A filter is an early-out optimization, not a correctness gate. If haiku
fails to judge a chunk the downstream critic/reviser (Stage 7) will still
catch unrealistic candidates — we'd rather waste one round of LLM than
silently drop every candidate in a chunk.
"""

from __future__ import annotations

import asyncio
import logging

from agents.simulator.blackboard import BatchBlackboard, Candidate
from agents.simulator.deps import AgentDeps
from agents.simulator.sub_agents.filter import FilterAgent
from agents.simulator.tracing import trace_scope

logger = logging.getLogger(__name__)


async def run_filter_realism(deps: AgentDeps, bb: BatchBlackboard) -> None:
    survivors = [c for c in bb.candidates if c.status == "sampled"]
    chunk_size = max(1, deps.settings.batch.filter_chunk_size)
    chunks: list[list[Candidate]] = [
        survivors[i : i + chunk_size] for i in range(0, len(survivors), chunk_size)
    ]

    semaphore = asyncio.Semaphore(max(1, deps.settings.batch.filter_concurrency))

    async def _dispatch(chunk_index: int, chunk: list[Candidate]) -> None:
        if not chunk:
            return
        async with semaphore:
            with trace_scope(
                chunk_index=chunk_index,
                chunk_candidate_indices=[c.index for c in chunk],
                stage="filter_realism",
            ):
                agent = FilterAgent(
                    deps,
                    engine_name=bb.engine_name,
                    user_query=bb.user_query,
                    chunk=[c.sampled_params for c in chunk],
                )
                result = await agent.run()
                if not result.committed:
                    logger.warning("filter chunk (size=%d) did not commit: %s", len(chunk), result.error)
                    # Fail-open: leave every candidate as sampled → proceeds to finalize.
                    for cand in chunk:
                        cand.filter_verdict = "PASS"
                        cand.filter_reason = "(filter failed to commit — passed through)"
                        cand.status = "filter_passed"
                    return

                verdicts = (result.output or {}).get("verdicts") or []
                # Index verdicts for O(1) lookup.
                by_idx = {v["index"]: v for v in verdicts if isinstance(v, dict)}
                for i, cand in enumerate(chunk):
                    v = by_idx.get(i)
                    if v is None:
                        cand.filter_verdict = "PASS"
                        cand.filter_reason = "(missing verdict — passed through)"
                        cand.status = "filter_passed"
                        continue
                    verdict = str(v.get("verdict", "PASS")).upper()
                    cand.filter_verdict = verdict
                    cand.filter_reason = str(v.get("reason", ""))
                    cand.status = "filter_passed" if verdict == "PASS" else "filter_rejected"

    await asyncio.gather(*(_dispatch(i, chunk) for i, chunk in enumerate(chunks)))

    bb.stats["filter"] = {
        "total_screened": len(survivors),
        "chunks": len(chunks),
        "passed": sum(1 for c in bb.candidates if c.status == "filter_passed"),
        "rejected": sum(1 for c in bb.candidates if c.status == "filter_rejected"),
    }
    bb.record_stage("stage6_filter_realism")
    bb.persist()
