"""Shared run state for the simulator multi-agent architecture.

A ``Blackboard`` is created once per ``simulate()`` call. Every sub-agent
reads and writes typed slots through the commit API, and its state is
persisted atomically after every commit to ``{run_dir}/blackboard.json``.

Budget counters live on the Blackboard so they survive re-dispatches across
revise cycles within the same run.
"""

from __future__ import annotations

import json
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable, Generic, Literal, TypeVar

from pydantic import BaseModel, ConfigDict, Field

from agents.simulator.agent.slot_schemas import (
    CritiqueArtifact,
    ExecutionArtifact,
    NarrativeArtifact,
    ParameterArtifact,
    ResearchNotes,
    ScenarioBrief,
)

TArtifact = TypeVar("TArtifact", bound=BaseModel)
PhaseStatus = Literal["pending", "running", "committed", "failed", "skipped"]


class Slot(BaseModel, Generic[TArtifact]):
    """One named slot on the Blackboard. Holds at most one committed artifact."""

    model_config = ConfigDict(validate_assignment=True)

    status: PhaseStatus = "pending"
    data: TArtifact | None = None
    revision: int = 0
    committed_at: str | None = None
    committed_by: str | None = None
    messages_ref: str | None = None
    failure_reason: str | None = None


class Blackboard(BaseModel):
    """Pydantic-v2 generic Blackboard with per-slot typed artifacts.

    ``validate_assignment=True`` guarantees that assigning ``slot.data = X``
    either succeeds with the correct artifact type or raises a
    ``ValidationError`` — the ``_sim_data`` dict drift problem is eliminated.
    """

    model_config = ConfigDict(validate_assignment=True, arbitrary_types_allowed=True)

    run_id: str
    session_key: str
    workspace_run_dir: str
    request: dict  # includes engine_name (pre-resolved)

    scout: Slot[ScenarioBrief] = Field(default_factory=lambda: Slot[ScenarioBrief]())
    research: Slot[ResearchNotes] = Field(default_factory=lambda: Slot[ResearchNotes]())
    narrative: Slot[NarrativeArtifact] = Field(
        default_factory=lambda: Slot[NarrativeArtifact]()
    )
    params: Slot[ParameterArtifact] = Field(
        default_factory=lambda: Slot[ParameterArtifact]()
    )
    critique: Slot[CritiqueArtifact] = Field(
        default_factory=lambda: Slot[CritiqueArtifact]()
    )
    execution: Slot[ExecutionArtifact] = Field(
        default_factory=lambda: Slot[ExecutionArtifact]()
    )

    agent_log: list[dict] = Field(default_factory=list)
    revision_log: list[dict] = Field(default_factory=list)
    tool_budgets: dict[str, int] = Field(default_factory=dict)  # "{agent}:{tool}" → remaining
    metrics: dict[str, float] = Field(default_factory=dict)
    started_at: str = Field(
        default_factory=lambda: datetime.now(timezone.utc).isoformat()
    )

    # ── Construction ────────────────────────────────────────────────

    @classmethod
    def new(
        cls,
        session_key: str,
        workspace: Path,
        request: dict,
    ) -> "Blackboard":
        run_id = (
            datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S")
            + "_"
            + uuid.uuid4().hex[:6]
        )
        run_dir = workspace / "runs" / run_id
        run_dir.mkdir(parents=True, exist_ok=True)
        return cls(
            run_id=run_id,
            session_key=session_key,
            workspace_run_dir=str(run_dir),
            request=request,
        )

    # ── Slot API ────────────────────────────────────────────────────

    def commit(
        self,
        slot_name: str,
        artifact: BaseModel,
        *,
        agent: str,
        messages_ref: str | None = None,
    ) -> None:
        slot: Slot = getattr(self, slot_name)
        slot.data = artifact  # pydantic enforces type on assignment
        slot.status = "committed"
        slot.revision += 1
        slot.committed_at = datetime.now(timezone.utc).isoformat()
        slot.committed_by = agent
        slot.messages_ref = messages_ref
        slot.failure_reason = None
        self.persist()

    def append(
        self,
        slot_name: str,
        item: BaseModel,
        *,
        agent: str,
        container_factory: Callable[[], BaseModel],
    ) -> None:
        """Append *item* to ``getattr(bb, slot_name).data.records``.

        If the slot is empty, ``container_factory()`` is called to construct
        the container. Re-commits the slot (bumps ``revision``) and persists.

        Simulator currently has no append-style slot, but this method is
        added here for API symmetry with the post-processor Blackboard (see
        plan §5 cross-plan coupling).
        """
        slot: Slot = getattr(self, slot_name)
        if slot.data is None:
            slot.data = container_factory()
        slot.data.records.append(item)  # type: ignore[attr-defined]
        slot.status = "committed"
        slot.revision += 1
        slot.committed_at = datetime.now(timezone.utc).isoformat()
        slot.committed_by = agent
        slot.failure_reason = None
        self.persist()

    def mark_failed(self, slot_name: str, *, reason: str, agent: str) -> None:
        slot: Slot = getattr(self, slot_name)
        slot.status = "failed"
        slot.failure_reason = reason
        slot.committed_by = agent
        self.persist()

    def mark_skipped(self, slot_name: str, reason: str) -> None:
        slot: Slot = getattr(self, slot_name)
        slot.status = "skipped"
        slot.failure_reason = reason
        self.persist()

    def log_dispatch(self, *, agent: str, phase: str, outcome: str) -> None:
        self.agent_log.append(
            {
                "ts": datetime.now(timezone.utc).isoformat(),
                "agent": agent,
                "phase": phase,
                "outcome": outcome,
            }
        )

    def log_revision(self, *, target: str, reason: str, revision_num: int) -> None:
        self.revision_log.append(
            {
                "ts": datetime.now(timezone.utc).isoformat(),
                "revision_num": revision_num,
                "target": target,
                "reason": reason,
            }
        )

    def record_metrics(self, **kv: float) -> None:
        for k, v in kv.items():
            self.metrics[k] = float(v)
        self.persist()

    # ── Budget API ──────────────────────────────────────────────────

    @staticmethod
    def budget_key(agent: str, tool_name: str) -> str:
        return f"{agent}:{tool_name}"

    def seed_budget(self, agent: str, tool_name: str, limit: int) -> None:
        self.tool_budgets[self.budget_key(agent, tool_name)] = int(limit)

    def consume_budget(self, agent: str, tool_name: str) -> bool:
        """Return True if budget was available (and decremented), False if exhausted.

        No budget seeded → unlimited (True, no decrement).
        """
        key = self.budget_key(agent, tool_name)
        if key not in self.tool_budgets:
            return True
        remaining = self.tool_budgets[key]
        if remaining <= 0:
            return False
        self.tool_budgets[key] = remaining - 1
        return True

    # ── Persistence (atomic write) ──────────────────────────────────

    def persist(self) -> None:
        path = Path(self.workspace_run_dir) / "blackboard.json"
        tmp = path.with_suffix(".json.tmp")
        tmp.write_text(self.model_dump_json(indent=2), encoding="utf-8")
        tmp.replace(path)  # atomic on POSIX

    @classmethod
    def load(cls, run_dir: Path) -> "Blackboard":
        path = run_dir / "blackboard.json"
        return cls.model_validate_json(path.read_text(encoding="utf-8"))

    # ── Context rendering (for sub-agent system prompts) ────────────

    _PHASE_ORDER = ("scout", "research", "narrative", "params", "critique", "execution")

    def to_context_block(self, *, focused_slot: str | None = None) -> str:
        """Render a compact XML-ish summary of all slots for injection into a prompt."""
        from agents.post_processor.utils.helpers import truncate_middle

        per_slot_budget = 6_000
        focused_budget = 12_000

        lines: list[str] = ["<blackboard>"]
        lines.append(
            f'  <request engine_name="{self.request.get("engine_name", "?")}" '
            f'modality="{self.request.get("modality", "?")}"/>'
        )
        for name in self._PHASE_ORDER:
            slot: Slot = getattr(self, name)
            if slot.status == "pending":
                lines.append(f'  <slot name="{name}" status="pending"/>')
                continue
            if slot.status == "skipped":
                lines.append(
                    f'  <slot name="{name}" status="skipped" '
                    f'reason="{slot.failure_reason or ""}"/>'
                )
                continue
            # committed / failed / running — render data if present
            data_json = ""
            if slot.data is not None:
                data_json = json.dumps(
                    slot.data.model_dump(), indent=2, default=str, ensure_ascii=False
                )
                budget = focused_budget if name == focused_slot else per_slot_budget
                data_json = truncate_middle(data_json, budget)
            reason_attr = (
                f' reason="{slot.failure_reason}"' if slot.failure_reason else ""
            )
            lines.append(
                f'  <slot name="{name}" status="{slot.status}" '
                f'revision="{slot.revision}" committed_at="{slot.committed_at}"'
                f"{reason_attr}>"
            )
            if data_json:
                lines.append(f"    <data>{data_json}</data>")
            lines.append("  </slot>")

        if self.agent_log:
            lines.append("  <recent_agent_log>")
            for entry in self.agent_log[-3:]:
                lines.append(f"    {json.dumps(entry, ensure_ascii=False)}")
            lines.append("  </recent_agent_log>")
        if self.revision_log:
            lines.append("  <recent_revision_log>")
            for entry in self.revision_log[-3:]:
                lines.append(f"    {json.dumps(entry, ensure_ascii=False)}")
            lines.append("  </recent_revision_log>")
        if self.tool_budgets:
            lines.append(
                f"  <tool_budgets>{json.dumps(self.tool_budgets, ensure_ascii=False)}</tool_budgets>"
            )
        lines.append("</blackboard>")
        return "\n".join(lines)
