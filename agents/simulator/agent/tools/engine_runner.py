"""Tool for running simulation engines.

Refactored in Phase 3 to read state from a ``Blackboard`` (multi-agent path)
while still accepting a legacy ``_sim_data`` dict for the single-agent path.
The two modes are auto-detected from the constructor argument type.

The execution gate becomes:
  - Blackboard mode: ``bb.critique.data.verdict == "PASS"``
  - Legacy mode:     ``sim_data["reflection"]["overall_pass"]`` (unchanged)

Both modes write the resulting ``output_path`` and signals back to their
respective state container so downstream tools can read it.
"""

from __future__ import annotations

import asyncio
import json
import logging
from pathlib import Path
from typing import TYPE_CHECKING, Any

from agents.post_processor.agent.tools.base import Tool

if TYPE_CHECKING:
    from agents.simulator.agent.blackboard import Blackboard

logger = logging.getLogger(__name__)


def _is_blackboard(state: object) -> bool:
    # Avoid importing Blackboard at module top-level (creates a circular import
    # via slot_schemas → blackboard during legacy-only entrypoints).
    from agents.simulator.agent.blackboard import Blackboard
    return isinstance(state, Blackboard)


class RunEngineTool(Tool):
    """Run a simulation engine with validated parameters."""

    name = "run_engine"
    description = (
        "Run a simulation engine with the given parameters. "
        "Returns the output file path and signal summaries. "
        "Gated on critic verdict == PASS (multi-agent) or reflection.overall_pass (legacy)."
    )

    def __init__(self, state: "Blackboard | dict[str, Any]") -> None:
        self._state = state

    @property
    def parameters(self) -> dict[str, Any]:
        return {
            "type": "object",
            "properties": {
                "engine_name": {
                    "type": "string",
                    "description": "Engine: 'mgipsim', 'neuromotion', 'pulse', 'wimusim', 'virtualhome'",
                    "enum": ["mgipsim", "neuromotion", "pulse", "wimusim", "virtualhome"],
                },
                "params": {
                    "type": "object",
                    "description": "Validated parameter dict for the engine",
                },
                "output_dir": {
                    "type": "string",
                    "description": "Directory to save results (default: simulated_result/)",
                },
                "output_format": {
                    "type": "string",
                    "description": "'json' or 'npz'",
                    "enum": ["json", "npz"],
                },
            },
            "required": ["engine_name", "params"],
        }

    # ── Mode-agnostic accessors ────────────────────────────────────

    def _gate_passed(self) -> tuple[bool, str]:
        """Return (passed, reason). Reason is empty when passed."""
        if _is_blackboard(self._state):
            crit = self._state.critique  # type: ignore[union-attr]
            if crit.status != "committed" or crit.data is None:
                return False, (
                    "Error: critic has not committed a verdict yet. "
                    "Engine may only run after Critic returns PASS."
                )
            verdict = crit.data.verdict
            if verdict == "PASS":
                return True, ""
            return False, (
                f"Error: Critic verdict is '{verdict}', not PASS. "
                "Engine execution is blocked."
            )

        # Legacy dict mode
        sim_data: dict[str, Any] = self._state  # type: ignore[assignment]
        reflection = sim_data.get("reflection")
        if reflection is None:
            return False, (
                "Error: No reflection found. You must call reflect_params and "
                "pass all checks before running the engine."
            )
        if not reflection.get("overall_pass"):
            failed = reflection.get("failed", "?")
            return False, (
                f"Error: Reflection did not pass ({failed} check(s) failed). "
                "Revise parameters and re-reflect before running the engine."
            )
        return True, ""

    def _output_dir_default(self) -> str:
        if _is_blackboard(self._state):
            return self._state.request.get("output_dir") or "simulated_result"  # type: ignore[union-attr]
        return self._state.get("output_dir") or "simulated_result"  # type: ignore[union-attr]

    def _narrative(self) -> str:
        if _is_blackboard(self._state):
            narr = self._state.narrative  # type: ignore[union-attr]
            if narr.status == "committed" and narr.data is not None:
                return narr.data.narrative_text
            return ""
        return self._state.get("narrative", "")  # type: ignore[union-attr]

    def _record_output(self, path: str, result: Any) -> None:
        """Write the output path back to the state container so downstream tools see it."""
        if _is_blackboard(self._state):
            # In multi-agent mode the Executor calls commit_execution explicitly.
            # We still stash the path on bb.request for visibility.
            self._state.request["last_output_path"] = path  # type: ignore[union-attr]
            return
        self._state["simulation_result"] = result  # type: ignore[index]
        self._state["output_path"] = path  # type: ignore[index]

    # ── Execute ────────────────────────────────────────────────────

    async def execute(
        self,
        engine_name: str,
        params: dict | str = "",
        output_dir: str | None = None,
        output_format: str = "json",
        **_: Any,
    ) -> str:
        if isinstance(params, str):
            try:
                params = json.loads(params)
            except (json.JSONDecodeError, TypeError):
                return f"Error: 'params' must be a valid JSON object, got: {params!r}"

        if not isinstance(params, dict):
            return f"Error: 'params' must be a dict, got {type(params).__name__}"

        passed, reason = self._gate_passed()
        if not passed:
            return reason

        try:
            from engines import EngineRegistry

            out_dir = output_dir or self._output_dir_default()
            narrative = self._narrative()
            extra_meta = {"narrative": narrative} if narrative else None

            result = await asyncio.to_thread(
                EngineRegistry.run,
                engine_name,
                params,
                output_dir=out_dir,
                output_format=output_format,
                extra_metadata=extra_meta,
            )

            # Locate the produced file (BaseEngine.run() saves to out_dir/engine_timestamp.format)
            out_path = Path(out_dir)
            candidates = sorted(
                out_path.glob(f"{engine_name}_*.{output_format}"),
                key=lambda p: p.stat().st_mtime,
                reverse=True,
            )
            output_path_str = str(candidates[0]) if candidates else str(
                result.metadata.get("_output_path", "") if hasattr(result, "metadata") else ""
            )
            self._record_output(output_path_str, result)

            lines = [
                "Simulation completed successfully.",
                f"Engine: {engine_name}",
                f"Output directory: {out_dir}",
            ]
            if output_path_str:
                lines.append(f"Output file: {output_path_str}")
            lines.append(f"Signals generated: {list(result.signals.keys())}")

            if result.time is not None:
                duration = result.time[-1] - result.time[0] if len(result.time) > 1 else 0
                lines.append(f"Duration: {duration:.2f} s ({len(result.time)} samples)")

            stats = result.statistics or result._compute_statistics()
            if stats:
                lines.append("\nSignal statistics:")
                for sig_name, sig_stats in stats.items():
                    lines.append(
                        f"  {sig_name}: "
                        f"min={sig_stats.get('min', '?'):.4f}, "
                        f"max={sig_stats.get('max', '?'):.4f}, "
                        f"mean={sig_stats.get('mean', '?'):.4f}, "
                        f"std={sig_stats.get('std', '?'):.4f}"
                    )

            return "\n".join(lines)

        except Exception as e:
            import traceback
            tb = traceback.format_exc()
            logger.error("Engine '%s' failed: %s\n%s", engine_name, e, tb)
            return f"Error running engine '{engine_name}': {e}\n\nTraceback:\n{tb}"
