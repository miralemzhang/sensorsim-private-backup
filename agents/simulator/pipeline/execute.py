"""Stage 8 — execute_persist.

Runs the engine on each finalized candidate and writes
``workspace/param_history/<engine>/<timestamp>_<hash>.json`` (params only,
plus minimal metadata — no narrative / subject_profile per the refactor plan).

Concurrency is capped at ``batch.execute_concurrency``. Failures follow
``on_execute_failure`` from config: ``continue`` (default) marks the
candidate ``status=execute_failed`` and moves on, ``abort`` raises.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import traceback
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from agents.simulator.blackboard import BatchBlackboard, Candidate
from agents.simulator.deps import AgentDeps
from agents.simulator.sampling.hash import params_hash

logger = logging.getLogger(__name__)


class ExecuteAborted(RuntimeError):
    """Raised when ``on_execute_failure == 'abort'`` and an engine call fails."""


async def run_execute_persist(
    deps: AgentDeps,
    bb: BatchBlackboard,
    *,
    output_dir: str | None = None,
    output_format: str = "json",
) -> None:
    from engines import EngineRegistry

    semaphore = asyncio.Semaphore(max(1, deps.settings.batch.execute_concurrency))
    out_dir_str = output_dir or "simulated_result"

    survivors = [c for c in bb.candidates if c.status == "finalized"]

    async def _run_one(cand: Candidate) -> None:
        async with semaphore:
            params = cand.final_params or cand.sampled_params
            try:
                result = await asyncio.to_thread(
                    EngineRegistry.run,
                    bb.engine_name,
                    params,
                    output_dir=out_dir_str,
                    output_format=output_format,
                    extra_metadata={"narrative": cand.narrative} if cand.narrative else None,
                )
            except Exception as exc:
                tb = traceback.format_exc()
                logger.error("execute: engine %s failed: %s\n%s", bb.engine_name, exc, tb)
                cand.status = "execute_failed"
                cand.error = f"{exc.__class__.__name__}: {exc}"
                if deps.settings.batch.on_execute_failure == "abort":
                    raise ExecuteAborted(str(exc)) from exc
                return

            # Prefer the path the engine just wrote (set by BaseEngine.run on
            # SimulationResult). Falls back to the legacy glob only when the
            # engine doesn't expose it — which is racy under concurrent
            # execution because filename collisions cause _find_output_file to
            # return the same most-recent file for every candidate.
            engine_path = getattr(result, "output_path", None)
            if engine_path:
                cand.output_path = engine_path
            else:
                out_path = _find_output_file(
                    Path(out_dir_str), bb.engine_name, output_format,
                )
                cand.output_path = str(out_path) if out_path else None
            cand.signal_summary = _signal_summary(result)
            cand.status = "executed"

            # Persist the param record (params only + tiny metadata).
            _save_param_record(
                workspace=Path(deps.workspace),
                engine_name=bb.engine_name,
                params=params,
                output_path=cand.output_path or "",
            )

    await asyncio.gather(*(_run_one(c) for c in survivors))

    bb.stats["execute"] = {
        "attempted": len(survivors),
        "succeeded": sum(1 for c in bb.candidates if c.status == "executed"),
        "failed": sum(1 for c in bb.candidates if c.status == "execute_failed"),
    }
    bb.record_stage("stage8_execute_persist")
    bb.persist()


# ════════════════════════════════════════════════════════════════════
# Helpers
# ════════════════════════════════════════════════════════════════════


def _find_output_file(out_dir: Path, engine_name: str, output_format: str) -> Path | None:
    """Locate the most recent ``<engine>_<ts>.<format>`` file BaseEngine saved."""
    if not out_dir.exists():
        return None
    candidates = sorted(
        out_dir.glob(f"{engine_name}_*.{output_format}"),
        key=lambda p: p.stat().st_mtime,
        reverse=True,
    )
    return candidates[0] if candidates else None


def _signal_summary(result: Any) -> dict[str, Any]:
    """Pull a small diagnostics-friendly summary from a SimulationResult."""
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


def _save_param_record(
    *, workspace: Path, engine_name: str, params: dict[str, Any], output_path: str
) -> Path:
    """Write the minimal param_history record.

    New schema (per refactor plan): only params + timestamp + engine_name +
    output_path. NO narrative / subject_profile / rationale.
    """
    history_dir = workspace / "param_history" / engine_name
    history_dir.mkdir(parents=True, exist_ok=True)

    ts = datetime.now(timezone.utc)
    h = params_hash(params)[:8]
    filename = f"{ts.strftime('%Y%m%d_%H%M%S')}_{h}.json"
    path = history_dir / filename

    record = {
        "timestamp": ts.isoformat(),
        "engine_name": engine_name,
        "params": params,
        "output_path": output_path,
    }
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(record, indent=2, default=str), encoding="utf-8")
    os.replace(tmp, path)
    return path
