"""Batch-level blackboard for the simulator agent.

One blackboard per CLI invocation / batch. Tracks the N-candidate pool
through all 8 pipeline stages and is serialized to
``<workspace>/runs/<run_id>/blackboard.json`` at every stage boundary so
long runs can be inspected mid-flight.

The blackboard is intentionally *per-batch* rather than *per-candidate*.
Stage-2 memory + Stage-3 param_bank are shared across candidates; stage
6-7 per-candidate fields live inside each :class:`Candidate`.
"""

from __future__ import annotations

import json
import logging
import os
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any


logger = logging.getLogger(__name__)


_CANDIDATE_STATUS = {
    "sampled",        # Stage 4 complete
    "invalid",        # failed engine.validate_params in Stage 4/5
    "pruned_local",   # dedup in Stage 5 (within pool or vs history)
    "constraint_rejected",  # Stage 5: violates an executable HARD memory constraint
    "filter_passed",  # LLM filter PASS in Stage 6
    "filter_rejected",
    "finalize_failed",
    "finalized",      # Stage 7 complete
    "executed",       # Stage 8 engine ran successfully
    "execute_failed", # Stage 8 engine raised
}


@dataclass
class Candidate:
    """One candidate's full lifecycle record across stages 4-8."""

    index: int
    sampled_params: dict[str, Any]
    status: str = "sampled"
    # Stage 5
    prune_reason: str | None = None
    params_hash: str | None = None
    # Stage 6 (filter)
    filter_verdict: str | None = None   # "PASS" | "REJECT"
    filter_reason: str | None = None
    # Stage 7 (critic/reviser/narrator)
    final_params: dict[str, Any] | None = None
    critic_log: list[dict[str, Any]] = field(default_factory=list)
    narrative: str | None = None
    # Stage 8 (execute)
    output_path: str | None = None
    signal_summary: dict[str, Any] | None = None
    error: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class BatchBlackboard:
    """Batch-level state shared across all pipeline stages."""

    run_id: str
    engine_name: str
    user_query: str
    modality: str
    workspace: Path
    created_at: str = field(
        default_factory=lambda: datetime.now(timezone.utc).isoformat()
    )

    # Stage 2 output: the memory text this batch reads from. Compiled
    # MEMORY.compiled.md when available, else raw MEMORY.md (see
    # ``memory_source``: "compiled" | "raw" | "none").
    memory_snapshot: str = ""
    memory_source: str = ""

    # Stage 2 coverage map: H2 section titles present in memory after stage 2
    # completes. Lets downstream stages do constraint-coverage checks without
    # re-parsing memory_snapshot.
    memory_section_titles: list[str] = field(default_factory=list)

    # Stage 3 output
    param_bank: dict[str, list[dict]] = field(default_factory=dict)

    # Stage 4-8 per-candidate state
    candidates: list[Candidate] = field(default_factory=list)

    # Rolling stage stats for dashboarding / the final summary.
    stats: dict[str, Any] = field(default_factory=dict)

    # Stage 5 cache: params hashes already on disk (params_history). Loaded
    # once per batch and reused by Stage 7's post-revise dedup gate. NOT
    # persisted (transient, potentially large).
    history_hashes: set[str] | None = field(default=None, repr=False)

    # ── Serialization ───────────────────────────────────────────────

    @property
    def run_dir(self) -> Path:
        return Path(self.workspace) / "runs" / self.run_id

    @property
    def file(self) -> Path:
        return self.run_dir / "blackboard.json"

    def persist(self) -> None:
        """Atomic write of the blackboard JSON to disk."""
        self.run_dir.mkdir(parents=True, exist_ok=True)
        payload = {
            "run_id": self.run_id,
            "engine_name": self.engine_name,
            "user_query": self.user_query,
            "modality": self.modality,
            "created_at": self.created_at,
            "memory_snapshot": self.memory_snapshot,
            "memory_source": self.memory_source,
            "memory_section_titles": self.memory_section_titles,
            "param_bank": self.param_bank,
            "candidates": [c.to_dict() for c in self.candidates],
            "stats": self.stats,
        }
        tmp = self.file.with_suffix(".tmp")
        tmp.write_text(json.dumps(payload, indent=2, default=str), encoding="utf-8")
        os.replace(tmp, self.file)

    # ── Queries ─────────────────────────────────────────────────────

    def survivors(self) -> list[Candidate]:
        """Candidates still alive after filter (status in {filter_passed,
        finalized, executed}). Used by downstream stages."""
        alive = {"filter_passed", "finalized", "executed"}
        return [c for c in self.candidates if c.status in alive]

    def record_stage(self, name: str, extra: dict[str, Any] | None = None) -> None:
        """Append a stage-completion marker to ``stats`` (for diagnostics)."""
        stage_log = self.stats.setdefault("stage_log", [])
        entry: dict[str, Any] = {
            "stage": name,
            "at": datetime.now(timezone.utc).isoformat(),
            "counts": {
                s: sum(1 for c in self.candidates if c.status == s)
                for s in sorted(_CANDIDATE_STATUS)
            },
        }
        if extra:
            entry.update(extra)
        stage_log.append(entry)


def new_run_id() -> str:
    """Compact, sortable, unique run id (UTC timestamp + short nonce)."""
    from uuid import uuid4
    ts = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S")
    return f"{ts}_{uuid4().hex[:6]}"
