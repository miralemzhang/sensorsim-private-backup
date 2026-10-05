"""Stage 7b — narrate (optional, batched).

For every ``finalized`` candidate, produce the free-text narrative with
the :class:`NarratorAgent`, ``batch.narrator_chunk_size`` candidates per
LLM call, ``batch.finalize_concurrency`` chunks in flight. Runs after
finalize and before execute so the narrative can travel into the engine
output's metadata exactly as before. Disabled by default
(``batch.narrator_enabled: false``); a candidate whose narrative is
missing from the LLM's reply simply keeps ``narrative=""`` — narration
never blocks execution.
"""

from __future__ import annotations

import asyncio
import logging

from agents.simulator.blackboard import BatchBlackboard, Candidate
from agents.simulator.deps import AgentDeps
from agents.simulator.sub_agents.narrator import NarratorAgent
from agents.simulator.tracing import trace_scope

logger = logging.getLogger(__name__)


async def run_narrate(deps: AgentDeps, bb: BatchBlackboard) -> None:
    # In pipelined mode (narrator off) finalized candidates may already be
    # executed; count them the same way for the skipped-stage record.
    enabled = deps.settings.batch.narrator_enabled
    done = {"finalized"} if enabled else {"finalized", "executed", "execute_failed", "execute_rejected"}
    survivors = [c for c in bb.candidates if c.status in done]
    if not enabled:
        bb.stats["narrate"] = {"skipped": True, "reason": "narrator_enabled=false",
                               "candidates": len(survivors)}
        bb.record_stage("stage7b_narrate")
        bb.persist()
        return

    chunk_size = max(1, deps.settings.batch.narrator_chunk_size)
    chunks: list[list[Candidate]] = [
        survivors[i : i + chunk_size] for i in range(0, len(survivors), chunk_size)
    ]
    semaphore = asyncio.Semaphore(max(1, deps.settings.batch.finalize_concurrency))
    failed_chunks = 0
    missing = 0

    async def _dispatch(chunk_index: int, chunk: list[Candidate]) -> None:
        nonlocal failed_chunks, missing
        async with semaphore:
            with trace_scope(
                stage="narrate",
                chunk_index=chunk_index,
                chunk_candidate_indices=[c.index for c in chunk],
            ):
                agent = NarratorAgent(
                    deps,
                    engine_name=bb.engine_name,
                    user_query=bb.user_query,
                    candidates=[(c.index, c.final_params or c.sampled_params) for c in chunk],
                )
                result = await agent.run()
            if not result.committed:
                failed_chunks += 1
                logger.warning("narrator chunk %d did not commit: %s", chunk_index, result.error)
                for c in chunk:
                    c.narrative = ""
                return
            by_idx: dict[int, str] = {}
            for entry in (result.output or {}).get("narratives") or []:
                if isinstance(entry, dict) and isinstance(entry.get("index"), int):
                    by_idx[entry["index"]] = str(entry.get("narrative", "")).strip()
            for c in chunk:
                text = by_idx.get(c.index, "")
                if not text:
                    missing += 1
                c.narrative = text

    if chunks:
        await _dispatch(0, chunks[0])   # warm the prompt cache first
    await asyncio.gather(*(_dispatch(i, chunk) for i, chunk in enumerate(chunks) if i > 0))

    bb.stats["narrate"] = {
        "candidates": len(survivors),
        "chunks": len(chunks),
        "failed_chunks": failed_chunks,
        "missing_narratives": missing,
        "narrated": sum(1 for c in survivors if c.narrative),
    }
    bb.record_stage("stage7b_narrate")
    bb.persist()
