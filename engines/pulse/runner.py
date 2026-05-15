"""Picklable subprocess entry point for Pulse engine execution.

The batch executor (agents/simulator/pipeline/execute.py) ships Pulse
candidates into a ProcessPoolExecutor — see ``BaseEngine.requires_subprocess_isolation``.
Each subprocess loads its own PyPulse instance, so the global C++ state
and ``os.chdir`` calls inside ``pulse_physiology_simulator.py`` no longer
collide across candidates.

The function returns a small dict (output_path + signal_summary) rather
than the full SimulationResult: the engine has already written the
signals to disk via ``BaseEngine.run()``, and shipping numpy arrays back
through pickle just to discard them would be wasteful.
"""

from __future__ import annotations

from typing import Any


def run_pulse_in_subprocess(
    params: dict[str, Any],
    output_dir: str,
    output_format: str,
    extra_metadata: dict[str, Any] | None,
) -> dict[str, Any]:
    """Run one Pulse simulation in the calling subprocess. Returns a
    picklable summary dict for the parent process to record on the candidate.
    """
    from engines import EngineRegistry

    result = EngineRegistry.run(
        "pulse",
        params,
        output_dir=output_dir,
        output_format=output_format,
        extra_metadata=extra_metadata,
    )

    return {
        "output_path": result.output_path,
        "signal_summary": _summarize(result),
    }


def _summarize(result) -> dict[str, Any]:
    """Mirror of pipeline.execute._signal_summary, kept local so the
    subprocess does not need to import agent-side modules."""
    summary: dict[str, Any] = {}
    signals = getattr(result, "signals", None) or {}
    summary["signals"] = list(signals.keys())
    time = getattr(result, "time", None)
    if time is not None and len(time) > 1:
        summary["duration_s"] = float(time[-1] - time[0])
        summary["n_samples"] = int(len(time))
    try:
        stats = getattr(result, "statistics", None) or result._compute_statistics()
        summary["stats"] = {
            k: {kk: float(vv) for kk, vv in v.items() if isinstance(vv, (int, float))}
            for k, v in stats.items()
        }
    except Exception:
        pass
    return summary
