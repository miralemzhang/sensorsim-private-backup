"""Stage 5 — prune_local.

Two dedup passes:

1. **Pool-internal**: canonical hash within the current candidate pool —
   earliest occurrence keeps the slot, later duplicates marked
   ``status=pruned_local`` with reason "pool-dup".
2. **Historical**: load every ``workspace/param_history/<engine>/*.json``
   record and hash its ``params`` field. Any current candidate whose hash
   matches a historical hash is marked ``status=pruned_local`` with reason
   "history-dup".

Stage 5 is also reused as the *post-revise dedup gate* in Stage 7 — see
:func:`check_post_revise_collision` for the one-candidate variant.
"""

from __future__ import annotations

import json
import logging
from pathlib import Path

from agents.simulator.blackboard import BatchBlackboard, Candidate
from agents.simulator.deps import AgentDeps
from agents.simulator.sampling.hash import params_hash

logger = logging.getLogger(__name__)


def load_history_hashes(workspace: Path, engine_name: str) -> set[str]:
    """Return the set of param-hashes already recorded on disk."""
    hashes: set[str] = set()
    history_dir = Path(workspace) / "param_history" / engine_name
    if not history_dir.exists():
        return hashes
    for path in sorted(history_dir.glob("*.json")):
        try:
            record = json.loads(path.read_text(encoding="utf-8"))
        except Exception as exc:
            logger.warning("Failed to parse history record %s: %s", path, exc)
            continue
        params = record.get("params")
        if isinstance(params, dict):
            hashes.add(params_hash(params))
    return hashes


def run_prune_local(deps: AgentDeps, bb: BatchBlackboard) -> None:
    history = load_history_hashes(Path(deps.workspace), bb.engine_name)

    seen_in_pool: set[str] = set()
    dropped_pool = 0
    dropped_history = 0

    for cand in bb.candidates:
        if cand.status != "sampled":
            # Already marked invalid etc. — leave alone.
            continue
        h = params_hash(cand.sampled_params)
        cand.params_hash = h

        if h in seen_in_pool:
            cand.status = "pruned_local"
            cand.prune_reason = "pool-dup"
            dropped_pool += 1
            continue
        if h in history:
            cand.status = "pruned_local"
            cand.prune_reason = "history-dup"
            dropped_history += 1
            continue
        seen_in_pool.add(h)

    bb.stats["prune_local"] = {
        "history_records": len(history),
        "dropped_pool_dup": dropped_pool,
        "dropped_history_dup": dropped_history,
        "survivors": sum(1 for c in bb.candidates if c.status == "sampled"),
    }
    bb.record_stage("stage5_prune_local")
    bb.persist()


def check_post_revise_collision(
    params: dict,
    *,
    history_hashes: set[str],
    survivor_hashes: set[str],
) -> tuple[bool, str | None]:
    """Single-candidate dedup used by Stage 7's post-revise gate.

    Returns ``(collision, reason)`` where ``reason`` is ``"history-dup"`` or
    ``"survivor-dup"`` on collision, else ``(False, None)``.
    """
    h = params_hash(params)
    if h in history_hashes:
        return True, "history-dup"
    if h in survivor_hashes:
        return True, "survivor-dup"
    return False, None
