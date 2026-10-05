"""Stage 3 — bank_synth.

Runs :class:`BankSynthAgent` to produce a pool of LLM-generated candidate
values for this engine's complex parameters. On failure the bank is left
empty and Stage 4 falls back to safe defaults (empty arrays).
"""

from __future__ import annotations

import asyncio
import logging
import re

from agents.simulator.blackboard import BatchBlackboard
from agents.simulator.deps import AgentDeps
from agents.simulator.sub_agents.bank_synth import BankSynthAgent, BANK_TARGETS

logger = logging.getLogger(__name__)


def render_constraints_for_bank(deps: AgentDeps, bb: BatchBlackboard) -> str:
    """The executable constraints of this batch (verified memory, curated,
    and THIS query's scenario constraints), one line each, with the bank
    targets they touch marked so the agent knows which pools to couple."""
    try:
        from agents.simulator.pipeline.prune import load_batch_constraints
        rules = (load_batch_constraints(deps, bb.engine_name, user_query=bb.user_query)
                 + load_batch_constraints(deps, bb.engine_name, tags=("SOFT",), user_query=bb.user_query))
    except Exception as exc:  # pragma: no cover - fail-open
        logger.warning("constraints unavailable for bank_synth: %s", exc)
        return ""
    targets = {name for name, _ in BANK_TARGETS.get(bb.engine_name, [])}
    lines = []
    for r in rules:
        params = list(r.predicate.params) if r.predicate is not None else []
        touched = [p for p in params if p in targets]
        note = (f" [involves bank targets: {', '.join(touched)}" + (" — JOINT pool needed]" if len(touched) >= 2 else "]")) if touched else ""
        lines.append(f"- [{r.tag}] {r.statement} :: {r.expr}{note}")
    return "\n".join(lines)


def group_targets(engine_name: str, rules) -> list[list[str]]:
    """Split the engine's bank targets into groups that one LLM call must
    produce together: targets tied by an executable constraint (a joint
    pool spans them) and targets whose description names another target
    (e.g. "fit within the duration bucket, see other bank entries").
    Everything else is its own group, so the calls run in parallel."""
    targets = [name for name, _ in BANK_TARGETS.get(engine_name, [])]
    if not targets:
        return []
    parent = {t: t for t in targets}

    def find(x: str) -> str:
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    def union(a: str, b: str) -> None:
        ra, rb = find(a), find(b)
        if ra != rb:
            parent[rb] = ra

    tset = set(targets)
    for r in rules or []:
        pred = getattr(r, "predicate", None)
        touched = [p for p in (pred.params if pred is not None else []) if p in tset]
        for other in touched[1:]:
            union(touched[0], other)
    for name, desc in BANK_TARGETS.get(engine_name, []):
        for other in targets:
            if other != name and re.search(rf"\b{re.escape(other)}\b", desc or ""):
                union(name, other)
    groups: dict[str, list[str]] = {}
    for t in targets:                       # keep BANK_TARGETS order inside and across groups
        groups.setdefault(find(t), []).append(t)
    return list(groups.values())


def _merge_group_bank(bank: dict, group: list[str], out: dict, dropped: list[str]) -> None:
    """Copy the keys a group call was allowed to produce (its targets and
    joint pools over them) into ``out``; anything else is dropped."""
    allowed = set(group)
    for key, val in (bank or {}).items():
        parts = [p.strip() for p in str(key).split("+")] if "+" in str(key) else [str(key)]
        if all(p in allowed for p in parts):
            out[key] = val
        else:
            dropped.append(str(key))


async def run_bank_synth(deps: AgentDeps, bb: BatchBlackboard) -> None:
    # Skip the LLM call entirely for engines with no bank targets.
    if not BANK_TARGETS.get(bb.engine_name):
        bb.param_bank = {}
        bb.stats["bank_synth"] = {"skipped": True, "reason": "no targets"}
        bb.record_stage("stage3_bank_synth")
        bb.persist()
        return

    constraints_text = render_constraints_for_bank(deps, bb)
    # Memory goes in as a cached system block (the batch snapshot: compiled
    # memory + this query's scenario constraints), capped like the other
    # stages' memory block.
    max_chars = int(getattr(deps.settings.batch, "memory_max_chars", 200_000) or 200_000)
    memory_text = (bb.memory_snapshot or "")[:max_chars]
    rules = []
    try:
        from agents.simulator.pipeline.prune import load_batch_constraints
        rules = (load_batch_constraints(deps, bb.engine_name, user_query=bb.user_query)
                 + load_batch_constraints(deps, bb.engine_name, tags=("SOFT",), user_query=bb.user_query))
    except Exception:  # pragma: no cover - fail-open
        pass
    groups = group_targets(bb.engine_name, rules)
    if not getattr(deps.settings.batch, "bank_synth_parallel", True):
        groups = [[t for g in groups for t in g]]
    sem = asyncio.Semaphore(max(1, int(getattr(deps.settings.batch, "bank_synth_concurrency", 8) or 8)))

    async def one(group: list[str]):
        async with sem:
            agent = BankSynthAgent(
                deps,
                engine_name=bb.engine_name,
                user_query=bb.user_query,
                bank_pool_size=deps.settings.batch.bank_pool_size,
                constraints_text=constraints_text,
                memory_text=memory_text,
                targets_subset=group if len(groups) > 1 else None,
            )
            return await agent.run()

    results = await asyncio.gather(*(one(g) for g in groups), return_exceptions=True)

    merged: dict = {}
    dropped: list[str] = []
    committed = 0
    iterations = 0
    tool_calls: list[str] = []
    errors: list[str] = []
    for group, res in zip(groups, results):
        if isinstance(res, BaseException):
            errors.append(f"{group}: {res.__class__.__name__}: {res}")
            logger.warning("bank_synth group %s failed: %s", group, res)
            continue
        iterations += res.iterations_used
        tool_calls.extend(res.tool_calls_made)
        if res.committed and res.output:
            bank = res.output.get("param_bank") or {}
            if not isinstance(bank, dict):
                logger.warning("bank_synth group %s returned non-dict param_bank: %r", group, bank)
                bank = {}
            committed += 1
            _merge_group_bank(bank, group, merged, dropped)
        else:
            errors.append(f"{group}: {res.error}")
            logger.warning("bank_synth group %s did not commit: %s", group, res.error)
    if dropped:
        logger.warning("bank_synth: pools outside the call's assignment dropped: %s", dropped)
    bb.param_bank = merged

    bb.stats["bank_synth"] = {
        "committed": committed == len(groups),
        "groups": [list(g) for g in groups],
        "calls": len(groups),
        "groups_committed": committed,
        "iterations_used": iterations,
        "tool_calls": tool_calls,
        "error": "; ".join(errors) if errors else None,
        "dropped_keys": dropped,
        "bank_sizes": {k: len(v) if isinstance(v, list) else 0 for k, v in bb.param_bank.items()},
    }
    bb.record_stage("stage3_bank_synth")
    bb.persist()
