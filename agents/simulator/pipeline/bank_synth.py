"""Stage 3 — bank_synth.

Runs :class:`BankSynthAgent` to produce a pool of LLM-generated candidate
values for this engine's complex parameters. On failure the bank is left
empty and Stage 4 falls back to safe defaults (empty arrays).
"""

from __future__ import annotations

import logging

from agents.simulator.blackboard import BatchBlackboard
from agents.simulator.deps import AgentDeps
from agents.simulator.sub_agents.bank_synth import BankSynthAgent, BANK_TARGETS

logger = logging.getLogger(__name__)


async def run_bank_synth(deps: AgentDeps, bb: BatchBlackboard) -> None:
    # Skip the LLM call entirely for engines with no bank targets.
    if not BANK_TARGETS.get(bb.engine_name):
        bb.param_bank = {}
        bb.stats["bank_synth"] = {"skipped": True, "reason": "no targets"}
        bb.record_stage("stage3_bank_synth")
        bb.persist()
        return

    agent = BankSynthAgent(
        deps,
        engine_name=bb.engine_name,
        user_query=bb.user_query,
        bank_pool_size=deps.settings.batch.bank_pool_size,
    )
    result = await agent.run()
    if result.committed and result.output:
        bank = result.output.get("param_bank") or {}
        if not isinstance(bank, dict):
            logger.warning("bank_synth returned non-dict param_bank: %r", bank)
            bank = {}
        bb.param_bank = bank
    else:
        logger.warning("bank_synth did not commit: %s", result.error)
        bb.param_bank = {}

    bb.stats["bank_synth"] = {
        "committed": result.committed,
        "iterations_used": result.iterations_used,
        "tool_calls": result.tool_calls_made,
        "error": result.error,
        "bank_sizes": {k: len(v) if isinstance(v, list) else 0 for k, v in bb.param_bank.items()},
    }
    bb.record_stage("stage3_bank_synth")
    bb.persist()
