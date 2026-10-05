"""Drive the SensorSim simulator agent (Stages 1-7) to sample B/P/H/E for the
PPDA-D IMU pipeline.

This runs the *real* batch-sampler agent — the same 8-stage pipeline CGM uses —
but stops after Stage 7 (finalize). Stage 8 (execute) is deliberately skipped:
instead of the registered REALDISP ``wimusim`` engine, the sampled parameters
are handed to :class:`ppda.generator.WIMUSimPPDAEngine`, which drives them with
PPDA's real fitted Dynamics (see ``run_ppda_llm`` / ``viz_ppda_llm``).

Pipeline (LLM stages in **bold**):
  1. resolve         Python   imu -> wimusim
  2. **prime_knowledge** LLM  domain knowledge / web
  3. **bank_synth**  LLM      pools for custom_B_overrides / loose_strap / ...
  4. sample          Python   mechanical draw over PARAMETERS.json + LLM pools
  5. prune_local     Python   dedup
  6. **filter_realism** LLM   realism screen
  7. **finalize**    LLM+Py   critic <-> reviser -> narrator

Output: ``ppda/agent_runs/imu_agent_params_<ts>.json`` with every finalized
candidate's ``final_params`` (+ narrative) and the per-stage yield stats. The
same file is consumed by the visualization driver.

Run:
    cd engines/wimusim
    # per-dataset banks (legacy): loops realdisp,realworld,mmfit
    PYTHONPATH=<repo_root> N_CANDIDATES=8 python -m ppda.run_agent
    # ONE unified bank (current): all datasets share latest_unified.json
    PYTHONPATH=<repo_root> PPDA_DATASETS=unified N_CANDIDATES=100 \
        BANK_POOL_SIZE=30 python -m ppda.run_agent
"""
from __future__ import annotations

import asyncio
import json
import os
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[3]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from dotenv import load_dotenv

load_dotenv(str(REPO_ROOT / ".env"))

from agents.simulator.blackboard import BatchBlackboard, new_run_id
from agents.simulator.config import load_deps, web_config_from
from agents.simulator.pipeline.bank_synth import run_bank_synth
from agents.simulator.pipeline.filter import run_filter_realism
from agents.simulator.pipeline.finalize import run_finalize
from agents.simulator.pipeline.prime_knowledge import run_prime_knowledge
from agents.simulator.pipeline.prune import run_prune_local
from agents.simulator.pipeline.resolve import run_resolve
from agents.simulator.pipeline.sample import run_sample
from agents.simulator.sampling.hash import params_hash
from agents.simulator.tracing import dump_trace, enable_tracing

from ppda.clips import ClipMeta, motion_context_text, representative

MODALITY = "imu"

# Datasets to run the agent for, each with its own fixed representative clip.
DATASETS = tuple(
    d.strip()
    for d in os.environ.get("PPDA_DATASETS", "realdisp,realworld,mmfit").split(",")
    if d.strip()
)

# Same "maximize intra-batch diversity, keep every candidate plausible" intent
# as the CGM demo query, re-worded for the IMU / WIMUSim domain.
USER_QUERY = (
    "Generate wearable IMU (accelerometer + gyroscope) traces from the WIMUSim "
    "engine using parameter combinations that are as diverse as possible, so the "
    "resulting batch covers a broad spectrum of realistic sensor conditions — "
    "different body sizes, sensor placements, strap fit, hardware noise/bias and "
    "mounting orientation. Avoid clustering around a single archetype: the goal is "
    "maximum intra-batch diversity while keeping every candidate physically "
    "plausible."
)

# Node-local output (the project network mount is intermittently unwritable);
# a best-effort copy to the project tree is attempted too.
OUT_DIR = Path(os.environ.get("PPDA_OUT_DIR", "/tmp/ppda_agent_runs"))
PROJECT_OUT_DIR = Path(__file__).resolve().parent / "agent_runs"


def _apply_fixed_motion(bb: BatchBlackboard, meta: ClipMeta) -> None:
    """Overwrite the motion placeholder fields of every sampled candidate with
    the fixed clip's REAL values, where the wimusim schema permits it, so the
    filter/critic review the same motion the generator will use.

    Schema limits (PARAMETERS.json): motion_activity_id ∈ 1-33, duration_s ≤ 600,
    sample_rate locked at 50 (cannot be set to the true 25/30 — conveyed via the
    MOTION CONTEXT text instead). Runs BEFORE prune so params_hash stays coherent.
    """
    aid = meta.activity_id
    # realdisp: pin to the clip's real REALDISP id. Others: no real id exists, so
    # pin to a neutral constant (1) — the generator ignores it; the MOTION CONTEXT
    # tells the reviewer it is non-applicable — this just stops the review from
    # being polluted by a meaningless per-candidate value.
    fixed_aid = int(aid) if (isinstance(aid, int) and 1 <= aid <= 33) else 1
    # The generator always uses the FULL native clip, so duration_s is a pure
    # placeholder. Set it to the real length when representable, else clamp to the
    # schema max (600) as a stable sentinel — the MOTION CONTEXT tells the reviewer
    # to report the true (possibly >600 s) full-clip duration regardless.
    fixed_dur = round(min(max(float(meta.duration_s), 0.5), 600.0), 3)
    for c in bb.candidates:
        p = c.sampled_params
        if not isinstance(p, dict):
            continue
        p["motion_activity_id"] = fixed_aid
        p["duration_s"] = fixed_dur
        # Keep the candidate's cached hash aligned with the mutated dict so
        # Stage-5 prune dedups on the real values.
        try:
            c.params_hash = params_hash(p)
        except Exception:  # noqa: BLE001 - hashing is best-effort here
            pass


async def run_stages(n_candidates: int, dataset: str, meta: ClipMeta) -> BatchBlackboard:
    # IMPORTANT: pass the config.yaml path explicitly. find_config() resolves
    # relative to CWD, and this module is launched from engines/wimusim, where
    # no config.yaml exists — the Config() fallback then uses the schema default
    # model for every stage instead of the real config's per-stage models
    # (haiku-4-5-20251001 / sonnet-5). (The old schema default,
    # claude-sonnet-4-20250514, was not accessible to this API key and 404-ed
    # every LLM stage.)
    deps, config = load_deps(config_path=REPO_ROOT / "config.yaml")
    deps.settings.batch.n_candidates = n_candidates

    # Per-agent LLM-call trace (opt-out via PPDA_TRACE=0). Records every LLM call
    # + tool call tagged by agent name (filter/critic/reviser/narrator/...), i.e.
    # the literal "per-agent log". Dumped to trace.json after finalize.
    trace_on = os.environ.get("PPDA_TRACE", "1") not in ("0", "false", "False")
    collector = enable_tracing(deps) if trace_on else None

    # For large N the mechanical sampler draws combinations over the bank_synth
    # pools; if the pools stay at the config default (15) many draws collide and
    # Stage-5 dedup nukes them — deflating yield for a config reason, not a
    # signal-quality one. Bump the per-param pool for large batches (env
    # BANK_POOL_SIZE wins). The bank_synth prompt sizes itself off this value.
    pool = int(os.environ.get("BANK_POOL_SIZE", "0")) or (30 if n_candidates >= 50 else deps.settings.batch.bank_pool_size)
    deps.settings.batch.bank_pool_size = pool

    # Redirect the agent workspace (per-stage blackboard persistence + memory)
    # to node-local storage: the project network mount is intermittently
    # throwing Errno 5 on writes, which would abort a long agent run.
    ws = Path(os.environ.get("PPDA_AGENT_WS", "/tmp/ppda_agent_ws"))
    ws.mkdir(parents=True, exist_ok=True)
    deps.workspace = ws
    deps.settings.workspace = str(ws)

    # Web search disabled: keeps the primer offline/deterministic and avoids the
    # duckduckgo network dependency (primer is fail-open, so knowledge still
    # comes from the LLM itself).
    web_cfg = None

    # Append the fixed clip's MOTION CONTEXT so filter/critic/narrator judge and
    # describe the sampled B/P/H/E against the ACTUAL motion (not a placeholder).
    query = USER_QUERY + motion_context_text(meta)

    bb = BatchBlackboard(
        run_id=new_run_id(),
        engine_name="",
        user_query=query,
        modality=MODALITY,
        workspace=ws,
    )
    bb.persist()

    # Per-stage wall-clock timing (seconds). This is what the advisor's "how long
    # does the whole pipeline take" question is measured against.
    timings: dict[str, float] = {}
    t_run0 = time.perf_counter()

    def _stage(label: str, t0: float) -> None:
        dt = time.perf_counter() - t0
        timings[label] = round(dt, 2)
        return dt

    t0 = time.perf_counter()
    run_resolve(bb); bb.persist()
    dt = _stage("resolve", t0)
    print(f"[1/7] resolve      -> engine={bb.engine_name}  ({dt:.1f}s)", flush=True)

    t0 = time.perf_counter()
    await run_prime_knowledge(deps, bb, web_config=web_cfg)
    dt = _stage("prime", t0)
    print(f"[2/7] prime        -> memory {len(bb.memory_snapshot)} chars  ({dt:.1f}s)", flush=True)

    t0 = time.perf_counter()
    await run_bank_synth(deps, bb)
    dt = _stage("bank_synth", t0)
    print(f"[3/7] bank_synth   -> banks={bb.stats.get('bank_synth', {}).get('bank_sizes')}  ({dt:.1f}s)", flush=True)

    t0 = time.perf_counter()
    run_sample(deps, bb, seed=None)
    # Pin the motion fields to the fixed clip's real values (schema-permitting)
    # BEFORE prune so the review sees the true motion and dedup stays coherent.
    _apply_fixed_motion(bb, meta)
    dt = _stage("sample", t0)
    print(f"[4/7] sample       -> {len(bb.candidates)} candidates "
          f"({bb.stats.get('sample', {}).get('invalid', 0)} invalid)  ({dt:.1f}s)", flush=True)

    t0 = time.perf_counter()
    run_prune_local(deps, bb)
    dt = _stage("prune", t0)
    print(f"[5/7] prune_local  -> {bb.stats.get('prune_local', {})}  ({dt:.1f}s)", flush=True)

    t0 = time.perf_counter()
    await run_filter_realism(deps, bb)
    dt = _stage("filter", t0)
    print(f"[6/7] filter       -> {bb.stats.get('filter', {})}  ({dt:.1f}s)", flush=True)

    t0 = time.perf_counter()
    await run_finalize(deps, bb)
    dt = _stage("finalize", t0)
    print(f"[7/7] finalize     -> {bb.stats.get('finalize', {})}  ({dt:.1f}s)", flush=True)

    timings["total_llm"] = round(time.perf_counter() - t_run0, 2)
    bb.stats["timings"] = timings
    print(f"\n[timing] LLM stages total = {timings['total_llm']:.1f}s "
          f"(pool={pool}, N={n_candidates}, dataset={dataset})", flush=True)

    # Dump the per-agent trace next to the blackboard (node-local; mirrored to the
    # project tree by run_one_dataset).
    if collector is not None:
        trace_path = Path(bb.workspace) / "runs" / bb.run_id / "trace.json"
        try:
            dump_trace(collector, trace_path, run_id=bb.run_id, dataset=dataset,
                       engine_name=bb.engine_name, user_query=bb.user_query)
            print(f"[trace] {collector.summarize()} -> {trace_path}", flush=True)
        except Exception as exc:  # noqa: BLE001 - tracing is best-effort
            print(f"[trace] dump skipped: {exc}", flush=True)
    return bb


def collect_finalized(bb: BatchBlackboard) -> list[dict]:
    """Prefer Stage-7 finalized (critic-refined) params; if finalize yielded
    nothing, fall back to Stage-6 realism-passed candidates' sampled_params, then
    to any candidate with sampled_params. These are still LLM-driven (bank_synth
    pools + mechanical sampling + realism screen)."""
    finalized = [
        {"index": c.index, "final_params": c.final_params,
         "narrative": c.narrative, "params_hash": c.params_hash, "source": "finalized"}
        for c in bb.candidates if c.status == "finalized" and c.final_params
    ]
    if finalized:
        return finalized

    passed = [
        {"index": c.index, "final_params": c.sampled_params,
         "narrative": None, "params_hash": c.params_hash, "source": "filter_passed"}
        for c in bb.candidates if c.status == "filter_passed" and c.sampled_params
    ]
    if passed:
        return passed

    return [
        {"index": c.index, "final_params": c.sampled_params,
         "narrative": None, "params_hash": c.params_hash, "source": c.status}
        for c in bb.candidates if c.sampled_params
    ]


def print_diagnostics(bb: BatchBlackboard) -> None:
    print("\n=== per-candidate diagnostics ===")
    for c in bb.candidates:
        err = (c.error or "")[:160]
        crit = f" critic_rounds={len(c.critic_log)}" if c.critic_log else ""
        print(f"  [{c.index}] {c.status}{crit}  err={err}")


def summarize(bb: BatchBlackboard) -> dict:
    from collections import Counter
    counts = Counter(c.status for c in bb.candidates)
    return {
        "n_candidates": len(bb.candidates),
        "status_counts": dict(counts),
        "finalized": counts.get("finalized", 0),
        "invalid": counts.get("invalid", 0),
        "pruned_local": counts.get("pruned_local", 0),
        "filter_rejected": counts.get("filter_rejected", 0),
        "finalize_failed": counts.get("finalize_failed", 0),
    }


def _write_retry(path: Path, data: str, attempts: int = 5) -> None:
    import time
    for i in range(attempts):
        try:
            path.write_text(data, encoding="utf-8")
            return
        except OSError as exc:  # flaky network mount (Errno 5)
            if i == attempts - 1:
                raise
            print(f"  write retry {i + 1}/{attempts} ({exc})", flush=True)
            time.sleep(1.0)


def _robust_project_write(name: str, data: str, attempts: int = 8) -> None:
    """Persist off node-local /tmp into the project tree with per-file retry —
    the /projects mount intermittently throws Errno 5 / 108."""
    import time
    dst = PROJECT_OUT_DIR / name
    for i in range(attempts):
        try:
            PROJECT_OUT_DIR.mkdir(parents=True, exist_ok=True)
            tmp = dst.with_suffix(dst.suffix + ".part")
            tmp.write_text(data, encoding="utf-8")
            os.replace(tmp, dst)
            print(f"project copy: {dst}")
            return
        except OSError as exc:
            if i == attempts - 1:
                print(f"project copy skipped (mount issue): {exc}")
                return
            time.sleep(1.5)


async def run_one_dataset(n: int, dataset: str) -> dict:
    """Run Stages 1-7 for one dataset against its fixed representative clip,
    persist per-dataset params + blackboard, and return the yield summary."""
    print(f"\n{'#' * 64}\n# dataset={dataset}  N={n}\n{'#' * 64}", flush=True)
    # Unified skeleton: one dataset-agnostic bank feeds all three PPDA datasets.
    # The bank params (body / placement / strap) are MOTION-agnostic, so we borrow
    # realdisp's representative clip only to give the realism reviewer a concrete
    # motion context. The bank file is written as latest_unified.json (or
    # latest_unified22.json under PPDA_SKELETON=22lk) and consumed by every dataset
    # at build time (adapter applies the overrides for all).
    rep_ds = "realdisp" if dataset == "unified" else dataset
    _pp, _seg, meta = representative(rep_ds)
    print(f"fixed clip: {meta.member}/{meta.clip_id}  activity={meta.label!r} "
          f"aid={meta.activity_id}  {meta.sample_rate:.0f}Hz  {meta.duration_s:.1f}s "
          f"({meta.n_frames} frames)", flush=True)

    bb = await run_stages(n, dataset, meta)

    finalized = collect_finalized(bb)
    summary = summarize(bb)
    print(f"\n=== YIELD SUMMARY [{dataset}] ===")
    for k, v in summary.items():
        print(f"  {k}: {v}")
    print_diagnostics(bb)
    if finalized:
        print(f"\ncollected {len(finalized)} usable param sets "
              f"(source={finalized[0]['source']})")

    OUT_DIR.mkdir(parents=True, exist_ok=True)
    ts = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S")
    payload = {
        "run_id": bb.run_id,
        "modality": MODALITY,
        "dataset": dataset,
        "engine_name": bb.engine_name,
        "user_query": bb.user_query,
        "motion_clip": meta.to_dict(),
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "summary": summary,
        "timings_s": bb.stats.get("timings"),
        "param_bank_sizes": bb.stats.get("bank_synth", {}).get("bank_sizes"),
        "finalized_candidates": finalized,
    }
    text = json.dumps(payload, indent=2, default=str)

    # Node-local (stable writes) + project mirror. Per-dataset filenames so the
    # three datasets don't clobber each other. Under PPDA_SKELETON=22lk we suffix
    # the file tag (unified -> unified22) so the 22-link bank never overwrites the
    # existing 19-link products (latest_unified.json etc.); build_trainset_22lk
    # reads latest_unified22.json.
    file_tag = f"{dataset}22" if os.environ.get("PPDA_SKELETON") == "22lk" else dataset
    _write_retry(OUT_DIR / f"imu_agent_params_{file_tag}_{ts}.json", text)
    _write_retry(OUT_DIR / f"latest_{file_tag}.json", text)
    print(f"\nsaved: {OUT_DIR / f'latest_{file_tag}.json'}")

    _robust_project_write(f"latest_{file_tag}.json", text)
    _robust_project_write(f"imu_agent_params_{file_tag}_{ts}.json", text)
    bb_path = Path(bb.workspace) / "runs" / bb.run_id / "blackboard.json"
    try:
        _robust_project_write(f"blackboard_{file_tag}_{bb.run_id}.json", bb_path.read_text())
    except OSError as exc:
        print(f"blackboard copy skipped: {exc}")
    trace_path = Path(bb.workspace) / "runs" / bb.run_id / "trace.json"
    if trace_path.exists():
        try:
            _robust_project_write(f"trace_{file_tag}_{bb.run_id}.json", trace_path.read_text())
        except OSError as exc:
            print(f"trace copy skipped: {exc}")

    return {"dataset": dataset, "finalized": len(finalized), "summary": summary,
            "timings_s": bb.stats.get("timings")}


async def main() -> int:
    n = int(os.environ.get("N_CANDIDATES", "8"))
    print(f"=== IMU agent run: N={n}, modality={MODALITY}, datasets={DATASETS} ===", flush=True)

    results: list[dict] = []
    for ds in DATASETS:
        results.append(await run_one_dataset(n, ds))

    print(f"\n{'=' * 64}\n=== OVERALL YIELD (per dataset) ===\n{'=' * 64}")
    for r in results:
        t = (r.get("timings_s") or {}).get("total_llm")
        print(f"  {r['dataset']:<10} finalized={r['finalized']}/{n}"
              + (f"  llm={t:.1f}s" if t else ""))

    return 0 if all(r["finalized"] for r in results) else 1


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
