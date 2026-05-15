"""Shared run state for the post-processor multi-agent architecture.

A ``Blackboard`` is created once per ``process()`` call. Every sub-agent
reads and writes typed slots through the commit API (replace or append),
and its state is persisted atomically after every commit to
``{run_dir}/blackboard.json``.

Numpy payloads live in a sibling ``SignalStore`` (see ``signal_store.py``)
because pydantic/JSON does not serialise ndarrays cleanly; the Blackboard
only carries Fact-Sheet numeric summaries in ``DataProfile.signals_summary``.

Budget counters (per-tool and per-sub-agent) live on the Blackboard so they
survive across dispatches within the same run.
"""

from __future__ import annotations

import json
import logging
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable, Generic, Literal, TypeVar

from pydantic import BaseModel, ConfigDict, Field

logger = logging.getLogger(__name__)

from agents.post_processor.agent.slot_schemas import (
    DataProfile,
    ModificationHistory,
    OutputArtifact,
    RealismReport,
    ValidationReport,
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
    ``ValidationError`` — drift between tool-layer dict semantics and
    downstream consumers is eliminated.
    """

    model_config = ConfigDict(validate_assignment=True, arbitrary_types_allowed=True)

    run_id: str
    session_key: str
    workspace_run_dir: str
    request: dict                           # simulation_path, narrative, params, output_path

    profile:       Slot[DataProfile]         = Field(default_factory=lambda: Slot[DataProfile]())
    diagnosis:     Slot[RealismReport]       = Field(default_factory=lambda: Slot[RealismReport]())
    modifications: Slot[ModificationHistory] = Field(default_factory=lambda: Slot[ModificationHistory]())
    validation:    Slot[ValidationReport]    = Field(default_factory=lambda: Slot[ValidationReport]())
    output:        Slot[OutputArtifact]      = Field(default_factory=lambda: Slot[OutputArtifact]())

    # Orchestrator + bookkeeping (not artifact slots).
    dispatch_log:    list[dict]       = Field(default_factory=list)
    agent_log:       list[dict]       = Field(default_factory=list)
    revision_log:    list[dict]       = Field(default_factory=list)
    tool_budgets:    dict[str, int]   = Field(default_factory=dict)   # "{agent}:{tool}" → remaining
    dispatch_counts: dict[str, int]   = Field(default_factory=dict)   # per sub-agent
    metrics:         dict[str, float] = Field(default_factory=dict)
    agent_models:    dict[str, str]   = Field(default_factory=dict)  # agent → served model
    started_at:      str              = Field(
        default_factory=lambda: datetime.now(timezone.utc).isoformat()
    )

    _PHASE_ORDER = (
        "profile", "diagnosis", "modifications", "validation", "output",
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
        slot.data = artifact                       # pydantic enforces type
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

        If the slot is empty, ``container_factory()`` constructs the
        container (e.g. ``ModificationHistory(records=[])``). ``item`` is
        appended to ``.records`` and the slot is re-committed, bumping
        ``revision`` by 1.

        Pydantic's ``validate_assignment=True`` re-validates the whole
        container on every append; at our scale (Modifier cap = 15) this is
        negligible versus a single LLM turn.
        """
        slot: Slot = getattr(self, slot_name)
        if slot.data is None:
            slot.data = container_factory()
        slot.data.records.append(item)             # type: ignore[attr-defined]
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

    # ── Cost reporting ──────────────────────────────────────────────

    def cost_summary(self, prices: dict[str, dict[str, float]]) -> dict:
        """Per-agent cost breakdown using the ACTUAL served model per agent.

        ``counterfactual_no_cache_usd`` is a SINGLE-PASS counterfactual ("what
        would this same set of tokens have cost without caching?"). It is NOT
        the A/B comparison metric — for that, use :meth:`ab_diff`.

        ``prices`` schema (all in $/MTok):
            {"anthropic/claude-sonnet-4-...": {
                "input": 3.0, "output": 15.0,
                "cache_write_5m": 3.75,
                "cache_write_1h": 6.0,
                "cache_read": 0.30,
            }, ...}
        """
        out: dict[str, dict] = {}
        for agent, model in self.agent_models.items():
            p = prices.get(model)
            if p is None:
                logger.warning("no price entry for model %s (agent %s) — skipping", model, agent)
                continue
            m = self.metrics
            prompt     = m.get(f"{agent}.prompt_tokens", 0)
            cwrite     = m.get(f"{agent}.cache_creation_input_tokens", 0)
            cwrite_5m  = m.get(f"{agent}.cache_creation_5m_input_tokens", 0)
            cwrite_1h  = m.get(f"{agent}.cache_creation_1h_input_tokens", 0)
            cread      = m.get(f"{agent}.cache_read_input_tokens", 0)
            completion = m.get(f"{agent}.completion_tokens", 0)

            # If split fields are 0 but total is non-zero (older Anthropic responses
            # without the per-TTL breakdown, or no mixed-TTL request), treat all
            # writes as 5m.
            if cwrite and not (cwrite_5m + cwrite_1h):
                cwrite_5m = cwrite

            non_cached = prompt - cwrite - cread
            if non_cached < 0:
                logger.warning(
                    "%s: prompt_tokens (%d) < cache_creation (%d) + cache_read (%d). "
                    "Assuming LiteLLM 'prompt_tokens = non-cached only' semantics.",
                    agent, prompt, cwrite, cread,
                )
                non_cached = prompt

            per_M = lambda n, rate: (n / 1_000_000) * rate
            base  = per_M(non_cached, p["input"])
            w5m   = per_M(cwrite_5m,  p["cache_write_5m"])
            w1h   = per_M(cwrite_1h,  p["cache_write_1h"])
            rd    = per_M(cread,      p["cache_read"])
            out_c = per_M(completion, p["output"])

            baseline_no_cache = per_M(non_cached + cwrite + cread, p["input"]) + out_c
            net = base + w5m + w1h + rd + out_c
            out[agent] = {
                "model": model,
                "non_cached_tokens":           non_cached,
                "cache_write_5m_tokens":       cwrite_5m,
                "cache_write_1h_tokens":       cwrite_1h,
                "cache_read_tokens":           cread,
                "completion_tokens":           completion,
                "counterfactual_no_cache_usd": baseline_no_cache,
                "net_cost_usd":                net,
            }

        out["__total__"] = {
            "counterfactual_no_cache_usd": sum(
                v["counterfactual_no_cache_usd"] for v in out.values()
            ),
            "net_cost_usd": sum(v["net_cost_usd"] for v in out.values()),
        }
        return out

    @staticmethod
    def ab_diff(pass_a: dict, pass_b: dict) -> dict:
        """Real A/B comparison: ``net_cost(A)`` vs ``net_cost(B)`` per agent + total.

        ``pass_a`` and ``pass_b`` are ``cost_summary()`` outputs from two runs on
        the same input. This is the acceptance metric — NOT cost_summary's
        single-pass counterfactual.
        """
        diff: dict[str, dict] = {}
        for agent in set(pass_a) | set(pass_b):
            a = pass_a.get(agent, {}).get("net_cost_usd", 0.0)
            b = pass_b.get(agent, {}).get("net_cost_usd", 0.0)
            diff[agent] = {
                "pass_a_net_usd": a,
                "pass_b_net_usd": b,
                "saved_usd":      a - b,
                "saved_pct":      (a - b) / a * 100 if a else 0.0,
            }
        return diff

    # ── Budget / dispatch-count API ─────────────────────────────────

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

    def bump_dispatch_count(self, agent: str) -> int:
        self.dispatch_counts[agent] = self.dispatch_counts.get(agent, 0) + 1
        return self.dispatch_counts[agent]

    # ── Persistence (atomic write) ──────────────────────────────────

    def persist(self) -> None:
        path = Path(self.workspace_run_dir) / "blackboard.json"
        tmp = path.with_suffix(".json.tmp")
        tmp.write_text(self.model_dump_json(indent=2), encoding="utf-8")
        tmp.replace(path)                           # atomic on POSIX

    @classmethod
    def load(cls, run_dir: Path) -> "Blackboard":
        path = run_dir / "blackboard.json"
        return cls.model_validate_json(path.read_text(encoding="utf-8"))

    # ── Context rendering (for sub-agent system prompts) ────────────

    def to_context_block(self, *, focused_slot: str | None = None) -> str:
        """Render a compact XML-ish summary of all slots for prompt injection."""
        from agents.post_processor.utils.helpers import truncate_middle

        per_slot_budget = 6_000
        focused_budget = 12_000

        lines: list[str] = ["<blackboard>"]
        req_sim = self.request.get("simulation_path", "?")
        lines.append(
            f'  <request simulation_path="{req_sim}" '
            f'output_path="{self.request.get("output_path", "?")}"/>'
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

        if self.dispatch_log:
            lines.append("  <recent_dispatch_log>")
            for entry in self.dispatch_log[-3:]:
                lines.append(f"    {json.dumps(entry, ensure_ascii=False)}")
            lines.append("  </recent_dispatch_log>")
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
        if self.dispatch_counts:
            lines.append(
                f"  <dispatch_counts>{json.dumps(self.dispatch_counts, ensure_ascii=False)}</dispatch_counts>"
            )
        lines.append("</blackboard>")
        return "\n".join(lines)
