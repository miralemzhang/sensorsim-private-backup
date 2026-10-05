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
from agents.simulator.pipeline.memory_block import build_memory_block
from agents.simulator.pipeline.rule_check import FILTER_MAY_REJECT_ON, RuleIndex
from agents.simulator.sub_agents.critic import schema_system_block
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
    # One memory block for the whole batch (union of present items) so every
    # chunk shares the same cached system prefix.
    memory_block, memory_stats = build_memory_block(
        deps, bb, (c.sampled_params for c in survivors)
    )
    rules = RuleIndex.build(schema_block=schema_system_block(bb.engine_name), memory_block=memory_block)
    downgraded: list[dict] = []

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
                    memory_block=memory_block,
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

                out = result.output or {}
                # Reject-only form (current schema): `rejects` lists the
                # rejected candidates, everyone else passes. The legacy
                # per-candidate `verdicts` list is still accepted.
                if isinstance(out.get("rejects"), list):
                    by_idx = {r["index"]: {**r, "verdict": "REJECT"} for r in out["rejects"]
                              if isinstance(r, dict) and isinstance(r.get("index"), int)}
                    missing_reason = "ok"
                else:
                    verdicts = out.get("verdicts") or []
                    by_idx = {v["index"]: v for v in verdicts if isinstance(v, dict)}
                    missing_reason = "(missing verdict — passed through)"
                for i, cand in enumerate(chunk):
                    v = by_idx.get(i)
                    if v is None:
                        cand.filter_verdict = "PASS"
                        cand.filter_reason = missing_reason
                        cand.status = "filter_passed"
                        continue
                    verdict = str(v.get("verdict", "PASS")).upper()
                    reason = str(v.get("reason", ""))
                    if verdict == "REJECT":
                        kind = rules.classify(v.get("rule"))
                        if kind not in FILTER_MAY_REJECT_ON:
                            downgraded.append({"index": cand.index, "reason": reason,
                                               "rule": str(v.get("rule", ""))[:160], "kind": kind})
                            verdict = "PASS"
                            reason = f"(REJECT downgraded: cited rule {kind}) {reason}"
                        else:
                            reason = f"[{kind}] {reason}"
                    cand.filter_verdict = verdict
                    cand.filter_reason = reason
                    cand.status = "filter_passed" if verdict == "PASS" else "filter_rejected"

    # Warm the prompt cache with the first chunk alone: with the full fan-out
    # every in-flight first call misses and each one pays the cache write
    # (measured: 8/10 chunks wrote the cache, 2 read it). After one call
    # completes, the rest hit the cached prefix.
    if chunks:
        await _dispatch(0, chunks[0])
    await asyncio.gather(*(_dispatch(i, chunk) for i, chunk in enumerate(chunks) if i > 0))

    bb.stats["filter"] = {
        "total_screened": len(survivors),
        "chunks": len(chunks),
        "passed": sum(1 for c in bb.candidates if c.status == "filter_passed"),
        "rejected": sum(1 for c in bb.candidates if c.status == "filter_rejected"),
        "rejects_downgraded": len(downgraded),
        "downgraded": downgraded,
        "memory_block": memory_stats,
    }
    bb.record_stage("stage6_filter_realism")
    bb.persist()
