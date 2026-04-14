"""Tool for running simulation engines."""

from __future__ import annotations

import asyncio
import json
import logging
from typing import Any

from agents.post_processor.agent.tools.base import Tool

logger = logging.getLogger(__name__)


class RunEngineTool(Tool):
    """Run a simulation engine with validated parameters."""

    name = "run_engine"
    description = (
        "Run a simulation engine with the given parameters. "
        "Returns the output file path and signal summaries."
    )

    def __init__(self, sim_data: dict[str, Any]) -> None:
        self._sim_data = sim_data

    @property
    def parameters(self) -> dict[str, Any]:
        return {
            "type": "object",
            "properties": {
                "engine_name": {
                    "type": "string",
                    "description": "Engine: 'mgipsim', 'neuromotion', or 'pulse'",
                    "enum": ["mgipsim", "neuromotion", "pulse"],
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

        # Finding 4 fix: gate on reflection — must have passed before running engine
        reflection = self._sim_data.get("reflection")
        if reflection is None:
            return (
                "Error: No reflection found. You must call reflect_params and pass "
                "all checks before running the engine."
            )
        if not reflection.get("overall_pass"):
            failed = reflection.get("failed", "?")
            return (
                f"Error: Reflection did not pass ({failed} check(s) failed). "
                "Revise parameters and re-reflect before running the engine."
            )

        try:
            from engines import EngineRegistry

            # Use the explicit output dir or the one set by the caller
            out_dir = output_dir or self._sim_data.get("output_dir") or "simulated_result"

            # Include narrative in metadata if available
            narrative = self._sim_data.get("narrative", "")
            extra_meta = {"narrative": narrative} if narrative else None

            # Finding 2 fix: run sync engine in a thread to avoid blocking the event loop
            result = await asyncio.to_thread(
                EngineRegistry.run,
                engine_name,
                params,
                output_dir=out_dir,
                output_format=output_format,
                extra_metadata=extra_meta,
            )

            # Store result in shared data
            self._sim_data["simulation_result"] = result
            self._sim_data["output_path"] = str(result.metadata.get("_output_path", ""))

            # Find the output file path from the result
            # BaseEngine.run() saves to out_dir/engine_timestamp.format
            from pathlib import Path
            out_path = Path(out_dir)
            candidates = sorted(out_path.glob(f"{engine_name}_*.{output_format}"), key=lambda p: p.stat().st_mtime, reverse=True)
            if candidates:
                self._sim_data["output_path"] = str(candidates[0])

            # Build summary
            lines = [
                f"Simulation completed successfully.",
                f"Engine: {engine_name}",
                f"Output directory: {out_dir}",
            ]

            if self._sim_data.get("output_path"):
                lines.append(f"Output file: {self._sim_data['output_path']}")

            lines.append(f"Signals generated: {list(result.signals.keys())}")

            if result.time is not None:
                duration = result.time[-1] - result.time[0] if len(result.time) > 1 else 0
                lines.append(f"Duration: {duration:.2f} s ({len(result.time)} samples)")

            # Basic statistics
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
