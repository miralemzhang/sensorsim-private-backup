"""Stage 1 — resolve.

Deterministic modality/channel → engine routing. Runs before any LLM call.
"""

from __future__ import annotations

from agents.simulator.blackboard import BatchBlackboard
from agents.simulator.engine_resolver import resolve_engine


def run_resolve(bb: BatchBlackboard) -> None:
    """Fill ``bb.engine_name`` from the blackboard's modality/channels.

    The constructor already requires ``engine_name``, but when it is an
    empty string we re-resolve it here. Useful when the CLI passes
    ``--modality`` without pre-resolving.
    """
    if not bb.engine_name:
        bb.engine_name = resolve_engine(bb.modality, bb.channels)
    bb.record_stage("stage1_resolve", extra={"engine_name": bb.engine_name})
