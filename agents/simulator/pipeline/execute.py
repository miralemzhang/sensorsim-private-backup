"""Stage 8 — execute_persist.

Runs the engine on each finalized candidate and writes
``<shared_output_root>/<engine_dir>/simulator/params_history/<timestamp>_<hash>.json``
(params only, plus minimal metadata — no narrative / subject_profile per the
refactor plan). The engine's signal output goes to the sibling ``raw_signal/``
directory unless ``output_dir`` is supplied as an override.

Concurrency is capped at ``batch.execute_concurrency``. Failures follow
``on_execute_failure`` from config: ``continue`` (default) marks the
candidate ``status=execute_failed`` and moves on, ``abort`` raises.

Engines whose native code is not thread-safe (``requires_subprocess_isolation``
True — e.g. Pulse with its shared PyPulse C++ state) are routed through a
ProcessPoolExecutor with ``max_tasks_per_child=1`` so a segfault in one
candidate cannot poison sibling candidates or the parent process.
"""

from __future__ import annotations

import asyncio
import json
import logging
import multiprocessing as mp
import os
import time
import traceback

import numpy as np
from concurrent.futures import ProcessPoolExecutor
from concurrent.futures.process import BrokenProcessPool
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from agents.simulator.blackboard import BatchBlackboard, Candidate
from agents.simulator.deps import AgentDeps
from agents.simulator.sampling.hash import params_hash

logger = logging.getLogger(__name__)


class ExecuteAborted(RuntimeError):
    """Raised when ``on_execute_failure == 'abort'`` and an engine call fails."""


# ── mgipsim Layer-D output guard (authoritative, model-truth) ──
# Stage 4 prevents the demographic over-dose vector by construction and the
# engine clamps blood glucose at the CGM "LO" floor (40 mg/dL), so episodic
# clinical hypoglycemia (level-1 <70, level-2 <54) is PRESERVED and delivered.
# This guard rejects only trajectories that are pathological as a whole:
#   1. min-threshold gate: any sample below _MGIPSIM_BG_FLOOR — a defense-in-depth
#      invariant; post-clip this never fires, but it catches negatives/sub-floor
#      values if the engine clamp is ever bypassed.
#   2. duration gate: more than _MGIPSIM_SEVERE_HYPO_MAX_FRAC of the day spent in
#      level-2 severe hypoglycemia (<= _MGIPSIM_SEVERE_HYPO_MGDL). An episodic hypo
#      event is well under this; a trace stuck low all day is an over-dosed-to-death
#      artifact, not a realistic CGM trace.
# On rejection the guard re-rolls random_seed (same patient, fresh meal/activity
# draw) a few times. Episodic hypo from a particular meal draw may resolve on
# re-roll; a sustained demographic over-dose won't, so it correctly rejects.
_MGIPSIM_BG_FLOOR = 20.0  # mg/dL; below this the ODE has diverged (post-clip: never)
_MGIPSIM_SEVERE_HYPO_MGDL = 54.0  # level-2 clinical hypoglycemia threshold
_MGIPSIM_SEVERE_HYPO_MAX_FRAC = 0.5  # reject if >50% of the day is <= 54 mg/dL
_MGIPSIM_OUTPUT_MAX_RETRIES = 2


def _mgipsim_output_reason(result: Any) -> str | None:
    """Return a reason string if the mgipsim blood_glucose output is pathological
    as a whole (sub-floor sample, or stuck in severe hypoglycemia most of the
    day), else None. Episodic clinical hypoglycemia passes."""
    signals = getattr(result, "signals", None) or {}
    bg = signals.get("blood_glucose")
    if bg is None:
        return None
    a = np.asarray(bg, dtype=float)
    if a.size == 0:
        return None
    # Gate 1 — min-threshold (defense-in-depth invariant; post-clip won't fire).
    if a.min() < _MGIPSIM_BG_FLOOR:
        neg = int((a < 0).sum())
        suffix = f", {neg} negative" if neg else ""
        return f"blood_glucose min={a.min():.1f} < floor {_MGIPSIM_BG_FLOOR} mg/dL{suffix}"
    # Gate 2 — duration: too much of the day in level-2 severe hypoglycemia.
    severe_frac = float(np.mean(a <= _MGIPSIM_SEVERE_HYPO_MGDL))
    if severe_frac > _MGIPSIM_SEVERE_HYPO_MAX_FRAC:
        return (
            f"blood_glucose spends {severe_frac * 100:.0f}% of the day "
            f"<= {_MGIPSIM_SEVERE_HYPO_MGDL:.0f} mg/dL "
            f"(> {_MGIPSIM_SEVERE_HYPO_MAX_FRAC * 100:.0f}% severe-hypo limit)"
        )
    return None


def _mgipsim_guard_sync(
    engine_name: str,
    params: dict[str, Any],
    out_dir_str: str,
    output_format: str,
    extra: dict[str, Any] | None,
    max_retries: int,
):
    """Synchronous core of the output guard (runs in a worker thread or in a
    pool process): re-roll ``random_seed`` while the blood_glucose output is
    non-physiological. Returns ``(result, accepted_params)`` on success, or
    ``(None, last_reason)`` if every attempt failed the physiology check.
    Orphan output files written by rejected attempts are removed best-effort."""
    from engines import EngineRegistry

    base_seed = params.get("random_seed")
    base_seed = base_seed if isinstance(base_seed, int) else 0
    last_reason: str | None = None
    for attempt in range(max_retries + 1):
        attempt_params = (
            params if attempt == 0 else {**params, "random_seed": base_seed + attempt}
        )
        result = EngineRegistry.run(
            engine_name,
            attempt_params,
            output_dir=out_dir_str,
            output_format=output_format,
            extra_metadata=extra,
        )
        reason = _mgipsim_output_reason(result)
        if reason is None:
            return result, attempt_params
        last_reason = reason
        logger.info(
            "execute: mgipsim attempt %d non-physiological (%s); re-rolling seed",
            attempt, reason,
        )
        orphan = getattr(result, "output_path", None)
        if orphan:
            try:
                os.remove(orphan)
            except OSError:
                pass
    return None, last_reason


async def _run_mgipsim_with_output_guard(
    engine_name: str,
    params: dict[str, Any],
    out_dir_str: str,
    output_format: str,
    extra: dict[str, Any] | None,
    max_retries: int,
):
    """Thread-path wrapper of :func:`_mgipsim_guard_sync`."""
    return await asyncio.to_thread(
        _mgipsim_guard_sync, engine_name, params, out_dir_str, output_format, extra, max_retries
    )


# ── Persistent process pool (pure-Python engines) ─────────────────────
# mgipsim's ODE loop is pure Python: 16 candidates in 16 threads took 7.3 s
# (GIL-serial), in 16 processes 0.6 s. Engines opt in with
# ``execute_in_process_pool``; the pool is spawned once per batch, ideally
# at the start (``start_execute_pool``) so the ~9 s interpreter + engine
# import per worker overlaps bank_synth / filter, and every worker is
# warmed with an engine import right away.

def warm_worker(engine_name: str) -> int:
    """Import the engine in a pool worker (spawn context starts empty)."""
    from engines import EngineRegistry
    EngineRegistry.get(engine_name)
    return os.getpid()


def run_candidate_in_worker(
    engine_name: str,
    params: dict[str, Any],
    out_dir_str: str,
    output_format: str,
    extra: dict[str, Any] | None,
    guard_mgipsim: bool,
    max_retries: int,
) -> dict[str, Any]:
    """Top-level (picklable) worker: run one candidate, return a plain dict
    (``output_path``, ``signal_summary``, ``accepted_params``) or
    ``{"rejected_reason": ...}`` when the mgipsim output guard rejected it."""
    from engines import EngineRegistry
    if guard_mgipsim:
        result, accepted = _mgipsim_guard_sync(engine_name, params, out_dir_str, output_format, extra, max_retries)
        if result is None:
            return {"rejected_reason": accepted}
        return {"output_path": result.output_path, "signal_summary": _signal_summary(result), "accepted_params": accepted}
    result = EngineRegistry.run(engine_name, params, output_dir=out_dir_str, output_format=output_format, extra_metadata=extra)
    return {"output_path": result.output_path, "signal_summary": _signal_summary(result), "accepted_params": params}


class ExecutePool:
    """A spawned ProcessPoolExecutor for one batch."""

    def __init__(self, engine_name: str, workers: int) -> None:
        self.engine_name = engine_name
        self.workers = max(1, int(workers))
        self._pool = ProcessPoolExecutor(max_workers=self.workers, mp_context=_SPAWN_CTX)
        self.started_at = time.perf_counter()
        self._warm: list = []

    def start(self) -> "ExecutePool":
        # One warm task per worker: each spawned interpreter imports the
        # engine now instead of on its first candidate.
        self._warm = [self._pool.submit(warm_worker, self.engine_name) for _ in range(self.workers)]
        return self

    async def run(self, fn, *args):
        loop = asyncio.get_running_loop()
        return await loop.run_in_executor(self._pool, fn, *args)

    def shutdown(self) -> None:
        try:
            self._pool.shutdown(wait=False, cancel_futures=True)
        except Exception:  # pragma: no cover - defensive
            pass


_POOLS: dict[str, ExecutePool] = {}


def engine_uses_process_pool(deps: AgentDeps, engine_name: str) -> bool:
    if not getattr(deps.settings.batch, "execute_process_pool", True):
        return False
    try:
        from engines import EngineRegistry
        cls = EngineRegistry._engines.get(engine_name)
    except Exception:  # pragma: no cover - defensive
        return False
    return bool(cls is not None and getattr(cls, "execute_in_process_pool", False)
                and not getattr(cls, "requires_subprocess_isolation", False))


def start_execute_pool(deps: AgentDeps, bb: BatchBlackboard) -> ExecutePool | None:
    """Spawn (and warm) the batch's process pool early; None when the
    engine stays on threads. Idempotent per run_id."""
    if bb.run_id in _POOLS:
        return _POOLS[bb.run_id]
    if not engine_uses_process_pool(deps, bb.engine_name):
        return None
    pool = ExecutePool(bb.engine_name, deps.settings.batch.execute_concurrency).start()
    _POOLS[bb.run_id] = pool
    logger.info("execute: spawned process pool for %s (%d workers)", bb.engine_name, pool.workers)
    return pool


def shutdown_execute_pool(bb: BatchBlackboard) -> None:
    pool = _POOLS.pop(bb.run_id, None)
    if pool is not None:
        pool.shutdown()


def _resolve_subprocess_runner(engine_name: str):
    """Return the picklable top-level callable for subprocess execution,
    or None if the engine doesn't need (or doesn't support) isolation."""
    if engine_name == "pulse":
        from engines.pulse.runner import run_pulse_in_subprocess
        return run_pulse_in_subprocess
    return None


# Module-level so it's importable for tests and unambiguous in tracebacks.
_SPAWN_CTX = mp.get_context("spawn")

# Thread caps for spawned children. With ``execute_concurrency`` ≫ 1 and
# default BLAS thread-pool sizes (~64 per process), 16 subprocesses ×
# 64 threads ≈ 1024 pthreads, which hits per-user OS limits on shared
# clusters and breaks every numpy import inside the children. Pulse's
# C++ simulator is single-threaded and doesn't need any BLAS
# parallelism, so we cap these for the children. Setting via
# ``os.environ.setdefault`` only affects spawn-context children
# (already-imported numpy in the parent keeps its current pool size)
# and leaves explicit user overrides alone.
_CHILD_THREAD_CAPS = {
    "OPENBLAS_NUM_THREADS": "1",
    "OMP_NUM_THREADS": "1",
    "MKL_NUM_THREADS": "1",
    "NUMEXPR_NUM_THREADS": "1",
    "VECLIB_MAXIMUM_THREADS": "1",
}
for _key, _val in _CHILD_THREAD_CAPS.items():
    os.environ.setdefault(_key, _val)


def _run_isolated_sync(runner, params, output_dir, output_format, extra_metadata):
    """Run ``runner`` in a brand-new single-worker subprocess pool.

    The pool is created and torn down per call. A worker SIGSEGV
    therefore corrupts only this pool — the parent's other in-flight
    candidates each own a separate pool and are unaffected.

    Spawned with ``mp_context=spawn`` so the child gets a fresh
    interpreter and re-imports PyPulse cleanly. Forking after the
    parent has touched the C++ engine module could copy a half-baked
    state into the child.
    """
    with ProcessPoolExecutor(max_workers=1, mp_context=_SPAWN_CTX) as pool:
        future = pool.submit(runner, params, output_dir, output_format, extra_metadata)
        return future.result()


class ExecuteRunner:
    """Runs the engine for candidates as they become ``finalized``.

    Built once per batch. ``submit(cand)`` schedules one candidate (bounded
    by ``batch.execute_concurrency``) and returns immediately, so Stage 7
    can hand candidates over the moment they finalize instead of waiting
    for the whole batch (candidate-level pipelining). ``drain()`` awaits
    everything in flight. ``run_execute_persist`` is the non-pipelined
    driver built on the same runner.
    """

    def __init__(
        self,
        deps: AgentDeps,
        bb: BatchBlackboard,
        *,
        output_dir: str | None = None,
        output_format: str = "json",
    ) -> None:
        from engines import EngineRegistry

        self._deps = deps
        self._bb = bb
        self._output_format = output_format
        raw_signal_dir = (
            Path(output_dir) if output_dir
            else deps.settings.raw_signal_dir(bb.engine_name)
        )
        raw_signal_dir.mkdir(parents=True, exist_ok=True)
        self._out_dir_str = str(raw_signal_dir)

        # Decide thread vs subprocess routing based on the engine's
        # thread-safety declaration. Engines that don't need isolation stay
        # on cheap in-process threads (asyncio.to_thread).
        self.requires_isolation = False
        self._subprocess_runner = None
        try:
            engine_cls = EngineRegistry._engines.get(bb.engine_name)
            if engine_cls is not None:
                self.requires_isolation = bool(
                    getattr(engine_cls, "requires_subprocess_isolation", False)
                )
                if self.requires_isolation:
                    self._subprocess_runner = _resolve_subprocess_runner(bb.engine_name)
                    if self._subprocess_runner is None:
                        logger.warning(
                            "execute: engine %s declares requires_subprocess_isolation "
                            "but no subprocess runner is registered; falling back to threads.",
                            bb.engine_name,
                        )
                        self.requires_isolation = False
        except Exception as exc:  # pragma: no cover - defensive
            logger.warning("execute: could not resolve engine class for %s: %s",
                           bb.engine_name, exc)

        self._concurrency = max(1, deps.settings.batch.execute_concurrency)
        self._semaphore = asyncio.Semaphore(self._concurrency)
        # Process pool (pure-Python engines): reuse the batch's pool if the
        # orchestrator started it early, else spawn now.
        self.use_pool = (not self.requires_isolation) and engine_uses_process_pool(deps, bb.engine_name)
        self._pool = start_execute_pool(deps, bb) if self.use_pool else None
        self.pool_broken = False
        self._tasks: list[asyncio.Task] = []
        self.attempted = 0
        self.errors = 0
        self._aborted: BaseException | None = None

    @property
    def aborted(self) -> bool:
        """True once an engine failure triggered ``on_execute_failure: abort``.
        Stage 7 polls this to stop spending LLM calls on a doomed batch."""
        return self._aborted is not None

    def submit(self, cand: Candidate) -> asyncio.Task:
        """Schedule one finalized candidate; returns the task."""
        self.attempted += 1
        task = asyncio.create_task(self._run_one(cand))
        self._tasks.append(task)
        return task

    async def drain(self) -> None:
        """Await every submitted candidate; re-raise an abort if one happened."""
        if self._tasks:
            await asyncio.gather(*self._tasks, return_exceptions=True)
        if self._aborted is not None:
            raise self._aborted

    async def _run_one(self, cand: Candidate) -> None:
        try:
            await self._execute(cand)
        except ExecuteAborted as exc:
            self._aborted = exc
            raise
        except Exception as exc:
            # Anything outside the engine call (e.g. params_history not
            # writable) must never be swallowed: the candidate is not
            # "executed" if its record was not persisted.
            self.errors += 1
            logger.error(
                "execute: candidate %s failed after/outside the engine call: %s\n%s",
                cand.index, exc, traceback.format_exc(),
            )
            cand.status = "execute_failed"
            cand.error = f"{exc.__class__.__name__}: {exc}"
            if self._deps.settings.batch.on_execute_failure == "abort":
                self._aborted = ExecuteAborted(str(exc))
                raise self._aborted from exc

    async def _execute(self, cand: Candidate) -> None:
        from engines import EngineRegistry

        deps, bb = self._deps, self._bb
        requires_isolation, subprocess_runner = self.requires_isolation, self._subprocess_runner
        out_dir_str, output_format, semaphore = self._out_dir_str, self._output_format, self._semaphore
        async with semaphore:
            params = cand.final_params or cand.sampled_params
            extra = {"narrative": cand.narrative} if cand.narrative else None
            try:
                if self.use_pool and self._pool is not None:
                    try:
                        out = await self._pool.run(
                            run_candidate_in_worker, bb.engine_name, params, out_dir_str, output_format,
                            extra, bb.engine_name == "mgipsim", _MGIPSIM_OUTPUT_MAX_RETRIES,
                        )
                    except BrokenProcessPool as exc:
                        # A worker died: finish this batch on threads instead.
                        logger.warning("execute: process pool broken (%s); falling back to threads", exc)
                        self.use_pool = False
                        self.pool_broken = True
                        shutdown_execute_pool(bb)
                        self._pool = None
                        out = None
                    if out is not None:
                        if out.get("rejected_reason"):
                            cand.status = "execute_rejected"
                            cand.error = f"non-physiological output: {out['rejected_reason']}"
                            logger.warning("execute: candidate %s rejected (%s)", cand.index, out["rejected_reason"])
                            return
                        params = out.get("accepted_params") or params
                        cand.output_path = out.get("output_path")
                        cand.signal_summary = out.get("signal_summary") or {}
                if self.use_pool and self._pool is not None:
                    pass   # done above
                elif requires_isolation and subprocess_runner is not None:
                    # Each candidate gets its OWN one-shot
                    # ProcessPoolExecutor (max_workers=1). A long-lived
                    # shared pool would mark itself BrokenProcessPool the
                    # moment any worker SIGSEGVs, poisoning sibling tasks
                    # even with max_tasks_per_child=1. Per-task pools
                    # cap blast radius at exactly one candidate.
                    summary_dict = await asyncio.to_thread(
                        _run_isolated_sync,
                        subprocess_runner,
                        params,
                        out_dir_str,
                        output_format,
                        extra,
                    )
                    cand.output_path = summary_dict.get("output_path")
                    cand.signal_summary = summary_dict.get("signal_summary") or {}
                elif bb.engine_name == "mgipsim":
                    # Layer-D output guard: re-roll the seed if the produced
                    # glucose trajectory broke physiology; reject if all attempts
                    # fail (see _run_mgipsim_with_output_guard).
                    result, accepted = await _run_mgipsim_with_output_guard(
                        bb.engine_name,
                        params,
                        out_dir_str,
                        output_format,
                        extra,
                        _MGIPSIM_OUTPUT_MAX_RETRIES,
                    )
                    if result is None:
                        cand.status = "execute_rejected"
                        cand.error = f"non-physiological output: {accepted}"
                        logger.warning(
                            "execute: candidate %s rejected (%s)", cand.index, accepted
                        )
                        return
                    params = accepted  # record the seed that produced accepted output
                    cand.output_path = result.output_path
                    cand.signal_summary = _signal_summary(result)
                else:
                    result = await asyncio.to_thread(
                        EngineRegistry.run,
                        bb.engine_name,
                        params,
                        output_dir=out_dir_str,
                        output_format=output_format,
                        extra_metadata=extra,
                    )
                    # BaseEngine.run() now sets result.output_path to the exact file
                    # it wrote — no more racy glob+mtime heuristic.
                    cand.output_path = result.output_path
                    cand.signal_summary = _signal_summary(result)
            except Exception as exc:
                tb = traceback.format_exc()
                logger.error("execute: engine %s failed: %s\n%s", bb.engine_name, exc, tb)
                cand.status = "execute_failed"
                cand.error = f"{exc.__class__.__name__}: {exc}"
                if deps.settings.batch.on_execute_failure == "abort":
                    raise ExecuteAborted(str(exc)) from exc
                return

            cand.status = "executed"

            # Persist the param record (params only + tiny metadata).
            _save_param_record(
                history_dir=deps.settings.params_history_dir(bb.engine_name),
                engine_name=bb.engine_name,
                params=params,
                output_path=cand.output_path or "",
            )

    def record_stats(self) -> None:
        bb = self._bb
        bb.stats["execute"] = {
            "attempted": self.attempted,
            "succeeded": sum(1 for c in bb.candidates if c.status == "executed"),
            "failed": sum(1 for c in bb.candidates if c.status == "execute_failed"),
            "rejected": sum(1 for c in bb.candidates if c.status == "execute_rejected"),
            "subprocess_isolation": self.requires_isolation,
            "process_pool": bool(self.use_pool),
            "process_pool_broken": self.pool_broken,
            "pipelined": bool(bb.stats.get("execute_pipelined", False)),
            "errors_outside_engine": self.errors,
            "aborted": self.aborted,
        }
        bb.record_stage("stage8_execute_persist")
        bb.persist()
        shutdown_execute_pool(bb)


async def run_execute_persist(
    deps: AgentDeps,
    bb: BatchBlackboard,
    *,
    output_dir: str | None = None,
    output_format: str = "json",
) -> None:
    """Non-pipelined driver: execute every ``finalized`` candidate now."""
    runner = ExecuteRunner(deps, bb, output_dir=output_dir, output_format=output_format)
    survivors = [c for c in bb.candidates if c.status == "finalized"]
    if runner.requires_isolation and survivors:
        logger.info(
            "execute: routing %s through per-task subprocess pools "
            "(concurrency=%d) for SIGSEGV isolation",
            bb.engine_name, runner._concurrency,
        )
    for c in survivors:
        runner.submit(c)
    await runner.drain()
    runner.record_stats()


# ════════════════════════════════════════════════════════════════════
# Helpers
# ════════════════════════════════════════════════════════════════════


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
    *, history_dir: Path, engine_name: str, params: dict[str, Any], output_path: str
) -> Path:
    """Write the minimal params_history record.

    New schema (per refactor plan): only params + timestamp + engine_name +
    output_path. NO narrative / subject_profile / rationale.
    """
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
