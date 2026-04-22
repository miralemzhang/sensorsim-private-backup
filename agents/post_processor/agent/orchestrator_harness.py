"""Post-processor OrchestratorHarness — drives the LLM Orchestrator loop.

Responsibilities:
  1. Deterministic pre-LLM setup (runs_cleanup, Blackboard, SignalStore,
     session, memory consolidation).
  2. Dispatch loop: read the Orchestrator's intent from ``bb.dispatch_log``,
     enforce structural rules, dispatch the named sub-agent.
  3. Enforce per-sub-agent dispatch caps and overall ``max_dispatches``.
  4. Apply the §9 fallback routing table when the LLM misbehaves.
  5. ``finally`` block: persist Blackboard + SignalStore, save session,
     consolidate memory — **unconditional** to guarantee no data loss.
  6. Return a ``ProcessingResult`` preserving the legacy public shape.
"""

from __future__ import annotations

import logging
import time
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, Callable

from agents.post_processor.agent.blackboard import Blackboard
from agents.post_processor.agent.runs_cleanup import RunsCleanup
from agents.post_processor.agent.signal_store import SignalStore
from agents.post_processor.agent.sub_agents.diagnostician import DiagnosticianAgent
from agents.post_processor.agent.sub_agents.modifier import ModifierAgent
from agents.post_processor.agent.sub_agents.orchestrator_agent import OrchestratorAgent
from agents.post_processor.agent.sub_agents.profiler import ProfilerAgent
from agents.post_processor.agent.sub_agents.reporter import ReporterAgent
from agents.post_processor.agent.sub_agents.validator import ValidatorAgent
from agents.post_processor.agent.subagent_base import SubAgentBase
from agents.post_processor.agent.tools.commit_diagnosis import CommitDiagnosisTool
from agents.post_processor.agent.tools.commit_modification import CommitModificationTool
from agents.post_processor.agent.tools.commit_output import CommitOutputTool
from agents.post_processor.agent.tools.commit_profile import CommitProfileTool
from agents.post_processor.agent.tools.commit_validation import CommitValidationTool
from agents.post_processor.agent.tools.data_loader import (
    InspectDataTool,
    LoadSimulationTool,
)
from agents.post_processor.agent.tools.data_saver import ExportReportTool, SaveProcessedTool
from agents.post_processor.agent.tools.dispatch_tools import (
    DispatchDiagnosticianTool,
    DispatchModifierTool,
    DispatchProfilerTool,
    DispatchReporterTool,
    DispatchValidatorTool,
    FinalizeTool,
)
from agents.post_processor.agent.tools.filesystem import ReadFileTool
from agents.post_processor.agent.tools.registry import ToolRegistry
from agents.post_processor.agent.tools.signal_analysis import (
    CompareReferenceTool,
    InspectSignalTool,
)
from agents.post_processor.agent.tools.signal_modifier import (
    AddMotionArtifactTool,
    AddSensorNoiseTool,
    AddSignalDriftTool,
    ModifySignalDynamicsTool,
)
from agents.post_processor.agent.slot_schemas import BINARY_SIGNAL_TYPES

if TYPE_CHECKING:
    from agents.post_processor.agent.deps import AgentDeps
    from agents.post_processor.agent.memory import MemoryConsolidator
    from agents.post_processor.config.schema import ToolsConfig
    from agents.post_processor.session.manager import Session, SessionManager

logger = logging.getLogger(__name__)


@dataclass
class ProcessingResult:
    """Public result shape — preserved for backwards compatibility with the
    legacy single-agent path. Multi-agent runs additionally have a Blackboard
    persisted at workspace/runs/{run_id}/blackboard.json.
    """

    output_path: str | None = None
    modifications: list[dict] = field(default_factory=list)
    realism_report: str = ""
    tools_used: list[str] = field(default_factory=list)
    # Multi-agent extras
    run_id: str | None = None
    abort_reason: str | None = None

    @classmethod
    def from_blackboard(cls, bb: Blackboard) -> "ProcessingResult":
        output = bb.output.data
        mods = bb.modifications.data.records if bb.modifications.data else []
        tools_used = [e.get("agent", "") for e in bb.agent_log if e.get("agent")]
        realism = bb.validation.data.summary if bb.validation.data else ""
        return cls(
            output_path=output.output_path if output else None,
            modifications=[m.model_dump() for m in mods],
            realism_report=realism,
            tools_used=tools_used,
            run_id=bb.run_id,
            abort_reason=None,
        )


class OrchestratorHarness:
    """Python-side dispatch loop for the post-processor multi-agent run."""

    _SUB_AGENT_FACTORIES: dict[str, Callable[..., SubAgentBase]] = {
        "profiler":      ProfilerAgent,
        "diagnostician": DiagnosticianAgent,
        "modifier":      ModifierAgent,
        "validator":     ValidatorAgent,
        "reporter":      ReporterAgent,
    }
    _SUB_AGENT_SLOTS: dict[str, str] = {
        "profiler":      "profile",
        "diagnostician": "diagnosis",
        "modifier":      "modifications",
        "validator":     "validation",
        "reporter":      "output",
    }

    def __init__(
        self,
        deps: "AgentDeps",
        session_manager: "SessionManager",
        memory_consolidator: "MemoryConsolidator",
        runs_cleanup: RunsCleanup,
        tools_config: "ToolsConfig",
    ) -> None:
        self._deps = deps
        self._session_manager = session_manager
        self._memory = memory_consolidator
        self._runs_cleanup = runs_cleanup
        self._tools_config = tools_config

    # ── Entrypoint ──────────────────────────────────────────────────

    async def run(
        self,
        simulation_path: str,
        narrative: str | None,
        parameters: dict | None,
        session_key: str,
        output_path: str | None,
    ) -> ProcessingResult:
        self._runs_cleanup.sweep()

        request = {
            "simulation_path": simulation_path,
            "narrative": narrative or "",
            "parameters": parameters or {},
            "output_path": output_path or "",
        }
        session = self._session_manager.get_or_create(session_key)
        await self._memory.maybe_consolidate_by_tokens(session)

        bb = Blackboard.new(
            session_key=session_key,
            workspace=self._deps.workspace,
            request=request,
        )
        signal_store = SignalStore(bb.workspace_run_dir)
        if output_path:
            signal_store.as_dict()["output_path"] = output_path

        start = time.monotonic()
        abort_reason: str | None = None
        try:
            abort_reason = await self._dispatch_loop(bb, signal_store, session)

        finally:
            # Unconditional persistence — rev 3 §7.
            mods = bb.modifications.data.records if bb.modifications.data else []
            bb.record_metrics(
                wall_clock_s=time.monotonic() - start,
                n_dispatches=float(len(bb.dispatch_log)),
                n_modifications=float(len(mods)),
            )
            self._session_manager.save(session)
            bb.persist()
            try:
                signal_store.persist()
            except Exception:
                logger.exception("orchestrator: SignalStore persist failed")
            try:
                await self._memory.consolidate_after_process(session)
            except Exception:
                logger.exception("orchestrator: memory consolidation failed")

        result = ProcessingResult.from_blackboard(bb)
        if abort_reason:
            result.abort_reason = abort_reason
        return result

    # ── Dispatch loop ────────────────────────────────────────────────

    async def _dispatch_loop(
        self,
        bb: Blackboard,
        signal_store: SignalStore,
        session: "Session",
    ) -> str | None:
        max_total = self._deps.settings.max_dispatches
        consecutive_invalid = 0
        max_invalid = max(
            1, self._deps.max_iterations_for("orchestrator") or 3
        )

        while True:
            total = len(bb.dispatch_log)
            if total >= max_total:
                # Forced close: Reporter if validator acceptable, else finalize.
                forced = self._force_close(bb)
                if forced is None:
                    return "max_dispatches reached; forced finalize"
                # Execute one more dispatch deterministically.
                await self._dispatch_sub_agent(
                    forced, bb, signal_store, session, source="force_close"
                )
                return f"max_dispatches reached; forced {forced}"

            # Ask Orchestrator for the next intent.
            pre = len(bb.dispatch_log)
            await self._run_orchestrator_agent(bb, session)
            if len(bb.dispatch_log) == pre:
                consecutive_invalid += 1
                if consecutive_invalid >= max_invalid:
                    fallback = self._fallback_action(bb)
                    if fallback is None:
                        return "orchestrator stuck — no fallback available"
                    bb.dispatch_log.append({
                        "action": fallback,
                        "rationale": "harness auto-routed (orchestrator non-responsive)",
                        "source": "fallback",
                    })
                    bb.persist()
                    consecutive_invalid = 0
                else:
                    continue
            else:
                consecutive_invalid = 0

            entry = bb.dispatch_log[-1]
            action = entry.get("action")
            if action == "finalize":
                return None

            # Translate action → sub-agent name.
            agent_name = self._agent_for_action(action)
            if agent_name is None:
                bb.dispatch_log.append({
                    "action": "harness_error",
                    "rationale": f"Unknown action from orchestrator: {action}",
                })
                bb.persist()
                continue

            # Structural-rule enforcement BEFORE dispatching.
            err = self._validate_dispatch(agent_name, entry, bb)
            if err is not None:
                # Append a synthetic user-visible error to dispatch_log; the
                # Orchestrator's next turn sees this and can self-correct.
                bb.dispatch_log.append({
                    "action": "rule_violation",
                    "rationale": err,
                    "last_attempted": action,
                })
                bb.persist()
                continue

            # Per-sub-agent cap enforcement.
            cap = self._deps.dispatch_cap_for(agent_name)
            used = bb.dispatch_counts.get(agent_name, 0)
            if cap is not None and used >= cap:
                bb.dispatch_log.append({
                    "action": "cap_exhausted",
                    "rationale": (
                        f"Per-agent cap reached: {agent_name} ({used}/{cap}). "
                        "Pick dispatch_validator, dispatch_reporter, or finalize."
                    ),
                })
                bb.persist()
                continue

            await self._dispatch_sub_agent(
                agent_name, bb, signal_store, session,
                entry=entry,
            )

    # ── Sub-agent dispatch ──────────────────────────────────────────

    async def _dispatch_sub_agent(
        self,
        agent_name: str,
        bb: Blackboard,
        signal_store: SignalStore,
        session: "Session",
        *,
        entry: dict | None = None,
        source: str = "orchestrator",
    ) -> None:
        slot = self._SUB_AGENT_SLOTS[agent_name]
        bb.bump_dispatch_count(agent_name)
        bb.log_dispatch(agent=agent_name, phase=slot, outcome=f"starting:{source}")

        # Thread the modifier target down into bb.request for this dispatch.
        saved_target = bb.request.get("target_deficiency_id")
        if agent_name == "modifier" and entry is not None:
            bb.request["target_deficiency_id"] = entry.get("target_deficiency_id")

        tools = self._build_tool_registry_for(agent_name, bb, signal_store)
        agent = self._SUB_AGENT_FACTORIES[agent_name](
            self._deps, bb, session, tools
        )
        try:
            await agent.run()
        except Exception as exc:
            logger.exception("orchestrator: %s raised", agent_name)
            bb.mark_failed(slot, reason=repr(exc), agent=agent_name)
            bb.log_dispatch(
                agent=agent_name, phase=slot, outcome=f"exception: {exc}"
            )
        finally:
            # Reset the modifier target so later dispatches don't inherit stale data.
            if saved_target is None:
                bb.request.pop("target_deficiency_id", None)
            else:
                bb.request["target_deficiency_id"] = saved_target

        slot_obj = getattr(bb, slot)
        outcome = (
            "committed" if slot_obj.status == "committed"
            else f"not-committed ({slot_obj.status})"
        )
        bb.log_dispatch(agent=agent_name, phase=slot, outcome=outcome)

    async def _run_orchestrator_agent(
        self, bb: Blackboard, session: "Session"
    ) -> None:
        tools = self._build_orchestrator_tool_registry(bb)
        agent = OrchestratorAgent(self._deps, bb, session, tools)
        try:
            await agent.run()
        except Exception as exc:
            logger.exception("orchestrator LLM run raised")
            bb.log_dispatch(
                agent="orchestrator",
                phase="routing",
                outcome=f"exception: {exc}",
            )

    # ── Structural rules (§9) ───────────────────────────────────────

    def _validate_dispatch(
        self,
        agent_name: str,
        entry: dict,
        bb: Blackboard,
    ) -> str | None:
        """Return an error string if *entry* violates a structural rule, else None."""
        # Rule 1: Profiler only when profile slot is pending.
        if agent_name == "profiler" and bb.profile.status != "pending":
            return (
                f"dispatch_profiler rejected: profile already "
                f"{bb.profile.status}. Profiler runs at most once per run."
            )
        # Rule 2: Diagnostician allowed any time after profile committed.
        if agent_name == "diagnostician" and bb.profile.status != "committed":
            return (
                "dispatch_diagnostician rejected: profile slot is not "
                "committed. Run dispatch_profiler first."
            )
        # Duplicate-action suppression (rule 7): no two consecutive
        # Diagnostician dispatches without intervening Modifier or Validator.
        if agent_name == "diagnostician":
            if self._just_dispatched(
                bb, "dispatch_diagnostician",
                skip_prefixes=("rule_violation", "cap_exhausted", "harness_error"),
            ):
                return (
                    "dispatch_diagnostician rejected: already dispatched "
                    "consecutively without a Modifier or Validator in between."
                )

        # Rule 3: Modifier requires committed diagnosis + valid target_id.
        if agent_name == "modifier":
            if bb.diagnosis.status != "committed" or bb.diagnosis.data is None:
                return "dispatch_modifier rejected: diagnosis not committed."
            target_id = entry.get("target_deficiency_id")
            target = next(
                (d for d in bb.diagnosis.data.deficiencies if d.id == target_id),
                None,
            )
            if target is None:
                available = ", ".join(
                    d.id for d in bb.diagnosis.data.deficiencies
                )
                return (
                    f"dispatch_modifier rejected: target_deficiency_id "
                    f"{target_id!r} not in current diagnosis. Available: "
                    f"[{available}]."
                )
            if (
                target.category == "report_only"
                or target.signal_type in BINARY_SIGNAL_TYPES
            ):
                return (
                    f"dispatch_modifier rejected: deficiency {target.id} is "
                    "report-only / ambient-binary; modifier support is "
                    "Future Work in rev 3."
                )
            # Duplicate target suppression.
            if self._just_dispatched_modifier_target(bb, target_id):
                return (
                    "dispatch_modifier rejected: same target_deficiency_id as "
                    "the immediately previous Modifier dispatch."
                )

        # Rule 4: Validator — allow after Modifier committed OR after a
        # committed pass-through diagnosis (all deficiencies report_only).
        if agent_name == "validator":
            mods_ready = bb.modifications.status == "committed"
            passthrough_ready = (
                bb.diagnosis.status == "committed"
                and bb.diagnosis.data is not None
                and all(
                    d.category == "report_only"
                    for d in bb.diagnosis.data.deficiencies
                )
            )
            if not (mods_ready or passthrough_ready):
                return (
                    "dispatch_validator rejected: no modifications committed "
                    "and no pass-through diagnosis to audit yet."
                )

        # Rule 5: Reporter requires committed, non-FAIL validation.
        if agent_name == "reporter":
            if bb.validation.status != "committed" or bb.validation.data is None:
                return "dispatch_reporter rejected: validation not committed."
            if bb.validation.data.verdict == "FAIL":
                return (
                    "dispatch_reporter rejected: validation.verdict == FAIL."
                )

        return None

    @staticmethod
    def _agent_for_action(action: str | None) -> str | None:
        return {
            "dispatch_profiler":      "profiler",
            "dispatch_diagnostician": "diagnostician",
            "dispatch_modifier":      "modifier",
            "dispatch_validator":     "validator",
            "dispatch_reporter":      "reporter",
        }.get(action or "")

    @staticmethod
    def _just_dispatched(
        bb: Blackboard,
        action: str,
        *,
        skip_prefixes: tuple[str, ...] = (),
    ) -> bool:
        """Return True if the most recent real dispatch was *action*, with no
        intervening sub-agent dispatch.

        Skip bookkeeping / error entries so rule_violation responses from the
        harness do not count as "intervening work".
        """
        for entry in reversed(bb.dispatch_log[:-1]):
            a = entry.get("action", "")
            if a in skip_prefixes or a in (
                "rule_violation", "cap_exhausted", "harness_error",
            ):
                continue
            return a == action
        return False

    @staticmethod
    def _just_dispatched_modifier_target(bb: Blackboard, target_id: str) -> bool:
        for entry in reversed(bb.dispatch_log[:-1]):
            if entry.get("action") == "dispatch_modifier":
                return entry.get("target_deficiency_id") == target_id
        return False

    # ── Fallbacks (§9 non-responsive table) ─────────────────────────

    @staticmethod
    def _fallback_action(bb: Blackboard) -> str | None:
        if bb.profile.status == "pending":
            return "dispatch_profiler"
        if bb.diagnosis.status == "pending":
            return "dispatch_diagnostician"
        # Pass-through or post-modifier validator
        mods_ready = bb.modifications.status == "committed"
        passthrough_ready = (
            bb.diagnosis.status == "committed"
            and bb.diagnosis.data is not None
            and all(
                d.category == "report_only"
                for d in bb.diagnosis.data.deficiencies
            )
        )
        if bb.validation.status == "pending" and (mods_ready or passthrough_ready):
            return "dispatch_validator"
        if (
            bb.validation.data is not None
            and bb.validation.data.verdict in ("GOOD", "IMPROVE_MORE")
            and bb.output.status == "pending"
        ):
            return "dispatch_reporter"
        return "finalize"

    @staticmethod
    def _force_close(bb: Blackboard) -> str | None:
        """When max_dispatches is hit: Reporter if validator acceptable, else None (→finalize)."""
        if (
            bb.validation.data is not None
            and bb.validation.data.verdict in ("GOOD", "IMPROVE_MORE")
            and bb.output.status == "pending"
        ):
            return "reporter"
        return None

    # ── Tool registries ─────────────────────────────────────────────

    def _build_orchestrator_tool_registry(self, bb: Blackboard) -> ToolRegistry:
        registry = ToolRegistry()
        registry.register(DispatchProfilerTool(bb))
        registry.register(DispatchDiagnosticianTool(bb))
        registry.register(DispatchModifierTool(bb))
        registry.register(DispatchValidatorTool(bb))
        registry.register(DispatchReporterTool(bb))
        registry.register(FinalizeTool(bb))
        return registry

    def _build_tool_registry_for(
        self,
        agent_name: str,
        bb: Blackboard,
        signal_store: SignalStore,
    ) -> ToolRegistry:
        store_dict = signal_store.as_dict()
        factories: dict[str, Callable[[], Any]] = {
            # Domain tools — by-reference store.
            "load_simulation": lambda: LoadSimulationTool(store_dict),
            "inspect_data":    lambda: InspectDataTool(store_dict),
            "inspect_signal":  lambda: InspectSignalTool(store_dict, bb=bb),
            "compare_reference": lambda: CompareReferenceTool(store_dict, bb=bb),
            "add_sensor_noise":      lambda: AddSensorNoiseTool(store_dict),
            "add_signal_drift":      lambda: AddSignalDriftTool(store_dict),
            "add_motion_artifact":   lambda: AddMotionArtifactTool(store_dict),
            "modify_signal_dynamics": lambda: ModifySignalDynamicsTool(store_dict),
            "save_processed":  lambda: SaveProcessedTool(store_dict),
            "export_report":   lambda: ExportReportTool(store_dict),
            # Reporter-side filesystem read (header check).
            "read_file":       lambda: ReadFileTool(self._deps.workspace),
            # Commit tools (one per sub-agent).
            "commit_profile":      lambda: CommitProfileTool(bb, signal_store),
            "commit_diagnosis":    lambda: CommitDiagnosisTool(bb),
            "commit_modification": lambda: CommitModificationTool(bb),
            "commit_validation":   lambda: CommitValidationTool(bb),
            "commit_output":       lambda: CommitOutputTool(bb),
        }
        allowlist: dict[str, frozenset[str]] = {
            "profiler":      ProfilerAgent.allowed_tools,
            "diagnostician": DiagnosticianAgent.allowed_tools,
            "modifier":      ModifierAgent.allowed_tools,
            "validator":     ValidatorAgent.allowed_tools,
            "reporter":      ReporterAgent.allowed_tools,
        }
        allowed = allowlist[agent_name]
        registry = ToolRegistry()
        for name in allowed:
            factory = factories.get(name)
            if factory is None:
                logger.warning(
                    "orchestrator: %s requested unknown tool %s", agent_name, name
                )
                continue
            registry.register(factory())
        return registry
