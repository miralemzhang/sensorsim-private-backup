"""[LEGACY — not used in production]

These were the tool wrappers the LLM ``OrchestratorAgent`` called to
write to ``bb.dispatch_log``. After the LLM Orchestrator was replaced by
the deterministic ``agent/state_machine.py``, the harness writes to
``dispatch_log`` directly (via ``DispatchIntent`` from ``slot_schemas.py``
plus an inline ``bb.dispatch_log.append(...) + bb.persist()``).

Kept in-repo for historical reference. NOT imported by
``orchestrator_harness.py`` anymore.

Original docstring:

    Orchestrator dispatch tools — the Orchestrator's entire tool surface.

    Dispatch tools are **log-append tools**, not commit tools: each validates
    arguments via ``DispatchIntent``, then appends one entry to
    ``bb.dispatch_log`` and persists. The ``OrchestratorHarness`` reads
    ``bb.dispatch_log[-1]`` to route the next sub-agent.

    The dispatch-validity rules (e.g. "Profiler can only run when profile slot
    is pending") are enforced at harness level, NOT here — dispatch tools only
    enforce schema validity. This lets the harness return a structured error
    that the Orchestrator LLM can self-correct from within the same run.
"""

from __future__ import annotations

from datetime import datetime, timezone
from typing import TYPE_CHECKING, Any

from pydantic import ValidationError

from agents.post_processor.agent.slot_schemas import DispatchIntent
from agents.post_processor.agent.tools.base import Tool

if TYPE_CHECKING:
    from agents.post_processor.agent.blackboard import Blackboard


def _record(bb: "Blackboard", intent: DispatchIntent) -> dict[str, Any]:
    entry: dict[str, Any] = {
        "ts": datetime.now(timezone.utc).isoformat(),
        **intent.model_dump(exclude_none=True),
    }
    bb.dispatch_log.append(entry)
    bb.persist()
    return entry


class _DispatchTool(Tool):
    """Shared implementation for dispatch_* tools that need only ``rationale``."""

    _action: str = ""

    def __init__(self, bb: "Blackboard") -> None:
        self._bb = bb

    @property
    def name(self) -> str:
        return self._action

    @property
    def description(self) -> str:
        return (
            f"Record the Orchestrator's decision to dispatch the "
            f"{self._action.replace('dispatch_', '')} sub-agent next."
        )

    @property
    def parameters(self) -> dict[str, Any]:
        return {
            "type": "object",
            "properties": {
                "rationale": {
                    "type": "string",
                    "description": (
                        "Why this sub-agent now, given the Blackboard state "
                        "(>= 20 chars). Stored in the dispatch log for audit."
                    ),
                },
            },
            "required": ["rationale"],
        }

    async def execute(self, rationale: str = "", **_: Any) -> str:
        try:
            intent = DispatchIntent(action=self._action, rationale=rationale)  # type: ignore[arg-type]
        except ValidationError as e:
            return f"Error: dispatch validation failed:\n{e}"
        _record(self._bb, intent)
        return f"Dispatch recorded: {self._action}."


class DispatchProfilerTool(_DispatchTool):
    _action = "dispatch_profiler"


class DispatchDiagnosticianTool(_DispatchTool):
    _action = "dispatch_diagnostician"


class DispatchValidatorTool(_DispatchTool):
    _action = "dispatch_validator"


class DispatchReporterTool(_DispatchTool):
    _action = "dispatch_reporter"


class DispatchModifierTool(Tool):
    """Dispatch Modifier — adds the required ``target_deficiency_id`` argument."""

    name = "dispatch_modifier"
    description = (
        "Dispatch the Modifier sub-agent to address ONE specific deficiency. "
        "target_deficiency_id MUST match a live Deficiency.id from the "
        "current diagnosis (copy the 8-hex id verbatim)."
    )

    def __init__(self, bb: "Blackboard") -> None:
        self._bb = bb

    @property
    def parameters(self) -> dict[str, Any]:
        return {
            "type": "object",
            "properties": {
                "rationale": {
                    "type": "string",
                    "description": "Why this deficiency next (>= 20 chars).",
                },
                "target_deficiency_id": {
                    "type": "string",
                    "description": "Exact 8-hex Deficiency.id to address.",
                },
            },
            "required": ["rationale", "target_deficiency_id"],
        }

    async def execute(
        self,
        rationale: str = "",
        target_deficiency_id: str = "",
        **_: Any,
    ) -> str:
        try:
            intent = DispatchIntent(
                action="dispatch_modifier",
                rationale=rationale,
                target_deficiency_id=target_deficiency_id or None,
            )
        except ValidationError as e:
            return f"Error: dispatch_modifier validation failed:\n{e}"
        _record(self._bb, intent)
        return (
            f"Dispatch recorded: dispatch_modifier "
            f"(target_deficiency_id={target_deficiency_id})."
        )


class FinalizeTool(Tool):
    """Finalize — the Orchestrator's exit."""

    name = "finalize"
    description = (
        "End the run. Provide a concise finalize_reason (>= 20 chars) "
        "stating why: e.g. 'output saved, realism validated', "
        "'validator FAIL', 'max_dispatches reached'."
    )

    def __init__(self, bb: "Blackboard") -> None:
        self._bb = bb

    @property
    def parameters(self) -> dict[str, Any]:
        return {
            "type": "object",
            "properties": {
                "rationale": {
                    "type": "string",
                    "description": "Why finalize now (>= 20 chars).",
                },
                "finalize_reason": {
                    "type": "string",
                    "description": "Machine-parseable reason tag.",
                },
            },
            "required": ["rationale", "finalize_reason"],
        }

    async def execute(
        self,
        rationale: str = "",
        finalize_reason: str = "",
        **_: Any,
    ) -> str:
        try:
            intent = DispatchIntent(
                action="finalize",
                rationale=rationale,
                finalize_reason=finalize_reason or None,
            )
        except ValidationError as e:
            return f"Error: finalize validation failed:\n{e}"
        _record(self._bb, intent)
        return f"Finalize recorded (reason={finalize_reason})."
