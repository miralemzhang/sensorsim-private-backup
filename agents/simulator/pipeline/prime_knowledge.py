"""Stage 2 — prime_knowledge.

Runs the :class:`PrimerAgent` once. On failure the pipeline proceeds with
whatever memory already exists (fail-open): an uninitialized memory is
still readable by the downstream filter / critic / reviser.
"""

from __future__ import annotations

import logging
from pathlib import Path

from agents.post_processor.config.schema import WebConfig

from agents.simulator.blackboard import BatchBlackboard
from agents.simulator.deps import AgentDeps
from agents.simulator.memory.global_memory import GlobalMemory
from agents.simulator.sub_agents.primer import PrimerAgent

logger = logging.getLogger(__name__)


async def run_prime_knowledge(
    deps: AgentDeps,
    bb: BatchBlackboard,
    *,
    web_config: WebConfig | None = None,
) -> None:
    agent = PrimerAgent(
        deps,
        engine_name=bb.engine_name,
        user_query=bb.user_query,
        web_config=web_config,
    )
    result = await agent.run()
    if not result.committed:
        logger.warning("primer did not commit: %s", result.error)

    # Snapshot memory state regardless of primer success — downstream
    # agents need something to read.
    mem = GlobalMemory(workspace=Path(deps.workspace), engine_name=bb.engine_name)
    bb.memory_snapshot = mem.read()
    bb.memory_section_titles = list(mem.sections().keys())
    bb.stats["primer"] = {
        "committed": result.committed,
        "iterations_used": result.iterations_used,
        "tool_calls": result.tool_calls_made,
        "output": result.output,
        "error": result.error,
    }
    bb.record_stage("stage2_prime_knowledge")
    bb.persist()
