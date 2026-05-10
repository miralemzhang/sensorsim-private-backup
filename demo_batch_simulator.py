"""Batch-generate ECG / Pulse parameter sets AND run the engine to produce simulated data.

Runs the full simulator workflow (Stages 1-8) against the Pulse Physiology
engine end-to-end: user query → resolve → prime → bank_synth → sample →
prune → filter → finalize → execute → simulated time-series on disk.

Run with:
    uv run demo_batch_simulator.py
"""

from __future__ import annotations

import asyncio
import json
import logging
import sys
from datetime import datetime, timezone
from pathlib import Path
from textwrap import shorten

# Ensure repo root is importable when launched from anywhere.
REPO_ROOT = Path(__file__).resolve().parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from agents.simulator.blackboard import BatchBlackboard, new_run_id
from agents.simulator.config import load_deps, web_config_from
from agents.simulator.pipeline.bank_synth import run_bank_synth
from agents.simulator.pipeline.execute import run_execute_persist
from agents.simulator.pipeline.filter import run_filter_realism
from agents.simulator.pipeline.finalize import run_finalize
from agents.simulator.pipeline.prime_knowledge import run_prime_knowledge
from agents.simulator.pipeline.prune import run_prune_local
from agents.simulator.pipeline.resolve import run_resolve
from agents.simulator.pipeline.sample import run_sample
from agents.simulator.tracing import TraceCollector, dump_trace, enable_tracing


N_CANDIDATES = 5
MODALITY = "cgm"
CHANNELS = ["blood_glucose"]  # mgipsim's CGM channel
USER_QUERY = (
    "Generate two 24-hour CGM (continuous glucose monitor) traces from the "
    "mgipsim glucose-insulin engine for adult T1DM patients on multiple-daily-"
    "injection (MDI) therapy with Novolin R rapid-acting boluses pre-meal and "
    "glargine basal in the evening. Patients should resemble subjects in the "
    "Shanghai T1DM dataset: East Asian adults, low-to-moderate carb intake "
    "(60-150 g/day total), HbA1c 7-8%, normal renal function, sedentary. "
    "Vary age (35-55 yr), body weight (60-75 kg), HbA1c (7.0-8.0 %), CIR "
    "(11-16 g/U), and bolus_multiplier (0.85-1.15) so the two traces span the "
    "intra-cohort variability of a moderately-controlled T1DM Chinese adult."
)
OUTPUT_DIR = REPO_ROOT / "outputs" / "cgm_batch"
SIMULATED_DIR = OUTPUT_DIR / "simulated"
OUTPUT_FORMAT = "json"


# ════════════════════════════════════════════════════════════════════
# Pretty-print helpers
# ════════════════════════════════════════════════════════════════════


def banner(title: str) -> None:
    line = "═" * 72
    print(f"\n{line}\n  {title}\n{line}")


def section(title: str) -> None:
    print(f"\n── {title} " + "─" * max(0, 70 - len(title)))


def dump_json(obj, *, max_chars: int = 4000) -> None:
    text = json.dumps(obj, indent=2, default=str, ensure_ascii=False)
    if len(text) > max_chars:
        print(text[:max_chars] + f"\n... [truncated, total {len(text)} chars]")
    else:
        print(text)


# ════════════════════════════════════════════════════════════════════
# Per-stage report functions
# ════════════════════════════════════════════════════════════════════


def report_resolve(bb: BatchBlackboard) -> None:
    banner("Stage 1 — Resolve (modality → engine)")
    print(f"modality        : {bb.modality}")
    print(f"resolved engine : {bb.engine_name}")


def report_primer(bb: BatchBlackboard) -> None:
    banner("Stage 2 — PrimerAgent (prime_knowledge)")
    stats = bb.stats.get("primer", {})
    print(f"committed       : {stats.get('committed')}")
    print(f"iterations used : {stats.get('iterations_used')}")
    print(f"tool calls      : {stats.get('tool_calls')}")
    if stats.get("error"):
        print(f"error           : {stats['error']}")
    section("primer output (raw)")
    dump_json(stats.get("output"))
    section("global memory snapshot (after primer)")
    snap = bb.memory_snapshot or "(empty)"
    print(snap if len(snap) <= 4000 else snap[:4000] + "\n... [truncated]")


def report_bank_synth(bb: BatchBlackboard) -> None:
    banner("Stage 3 — BankSynthAgent (bank_synth)")
    stats = bb.stats.get("bank_synth", {})
    print(f"committed       : {stats.get('committed')}")
    print(f"iterations used : {stats.get('iterations_used')}")
    print(f"tool calls      : {stats.get('tool_calls')}")
    print(f"bank sizes      : {stats.get('bank_sizes')}")
    if stats.get("error"):
        print(f"error           : {stats['error']}")
    section("param_bank (full)")
    dump_json(bb.param_bank, max_chars=6000)


def report_sample(bb: BatchBlackboard) -> None:
    banner("Stage 4 — Mechanical sampling (Python)")
    stats = bb.stats.get("sample", {})
    print(f"n_candidates : {stats.get('n_candidates')}")
    print(f"invalid      : {stats.get('invalid')}")
    section("first 3 sampled candidates")
    for cand in bb.candidates[:3]:
        print(f"\n[candidate {cand.index}] status={cand.status}")
        if cand.prune_reason:
            print(f"  prune_reason: {cand.prune_reason}")
        dump_json(cand.sampled_params, max_chars=2000)


def report_prune(bb: BatchBlackboard) -> None:
    banner("Stage 5 — prune_local (dedup)")
    dump_json(bb.stats.get("prune_local", {}))
    pruned = [c for c in bb.candidates if c.status == "pruned_local"]
    if pruned:
        section(f"pruned candidates ({len(pruned)})")
        for c in pruned[:5]:
            print(f"  [{c.index}] reason={c.prune_reason} hash={c.params_hash}")


def report_filter(bb: BatchBlackboard) -> None:
    banner("Stage 6 — FilterAgent (filter_realism)")
    dump_json(bb.stats.get("filter", {}))
    section("verdicts (first 10 PASS, first 5 REJECT)")
    passes = [c for c in bb.candidates if c.status == "filter_passed"]
    rejects = [c for c in bb.candidates if c.status == "filter_rejected"]
    print(f"\nPASS sample ({len(passes)} total):")
    for c in passes[:10]:
        reason = shorten(c.filter_reason or "", width=100, placeholder="…")
        print(f"  [{c.index}] {c.filter_verdict}: {reason}")
    print(f"\nREJECT sample ({len(rejects)} total):")
    for c in rejects[:5]:
        reason = shorten(c.filter_reason or "", width=100, placeholder="…")
        print(f"  [{c.index}] {c.filter_verdict}: {reason}")


def report_finalize(bb: BatchBlackboard) -> None:
    banner("Stage 7 — Critic ⇄ Reviser ⇄ Narrator (finalize)")
    dump_json(bb.stats.get("finalize", {}))

    finalized = [c for c in bb.candidates if c.status == "finalized"]
    failed = [c for c in bb.candidates if c.status == "finalize_failed"]

    section(f"finalize_failed ({len(failed)})")
    for c in failed[:10]:
        err = shorten(c.error or "", width=140, placeholder="…")
        print(f"  [{c.index}] {err}")

    section(f"finalized samples (first 3 of {len(finalized)})")
    for c in finalized[:3]:
        print(f"\n[candidate {c.index}] hash={c.params_hash}")
        print("  critic_log:")
        for entry in c.critic_log:
            reason = shorten(entry.get("reason", ""), width=120, placeholder="…")
            print(
                f"    round={entry['round']}  verdict={entry['verdict']}  reason={reason}"
            )
            for sug in entry.get("suggestions", [])[:3]:
                print(f"      • {shorten(sug, width=120, placeholder='…')}")
        print("  narrative:")
        narrative = (c.narrative or "(empty)").strip()
        print("    " + shorten(narrative, width=400, placeholder="…"))
        print("  final_params (preview):")
        dump_json(c.final_params, max_chars=1500)


def report_execute(bb: BatchBlackboard) -> None:
    banner("Stage 8 — Engine execute + persist (simulated data)")
    dump_json(bb.stats.get("execute", {}))

    executed = [c for c in bb.candidates if c.status == "executed"]
    failed = [c for c in bb.candidates if c.status == "execute_failed"]

    section(f"execute_failed ({len(failed)})")
    for c in failed[:10]:
        err = shorten(c.error or "", width=140, placeholder="…")
        print(f"  [{c.index}] {err}")

    section(f"executed samples (first 5 of {len(executed)})")
    for c in executed[:5]:
        print(f"\n[candidate {c.index}] hash={c.params_hash}")
        print(f"  output_path : {c.output_path}")
        summary = c.signal_summary or {}
        print(f"  signals     : {summary.get('signals')}")
        if "duration_s" in summary:
            print(f"  duration_s  : {summary['duration_s']:.1f}")
        if "n_samples" in summary:
            print(f"  n_samples   : {summary['n_samples']}")
        if "stats" in summary:
            print("  stats:")
            dump_json(summary["stats"], max_chars=800)


# ════════════════════════════════════════════════════════════════════
# Persistence
# ════════════════════════════════════════════════════════════════════


def save_run_manifest(bb: BatchBlackboard, out_dir: Path) -> Path:
    """Dump every candidate's params + simulated output path to one JSON file."""
    out_dir.mkdir(parents=True, exist_ok=True)
    executed = [c for c in bb.candidates if c.status == "executed"]
    finalized_or_executed = [
        c for c in bb.candidates if c.status in {"finalized", "executed"}
    ]
    payload = {
        "run_id": bb.run_id,
        "engine_name": bb.engine_name,
        "modality": bb.modality,
        "user_query": bb.user_query,
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "n_executed": len(executed),
        "n_total_candidates": len(bb.candidates),
        "stage_stats": bb.stats,
        "candidates": [
            {
                "index": c.index,
                "status": c.status,
                "params_hash": c.params_hash,
                "final_params": c.final_params,
                "narrative": c.narrative,
                "output_path": c.output_path,
                "signal_summary": c.signal_summary,
                "error": c.error,
            }
            for c in finalized_or_executed
        ],
    }
    ts = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S")
    path = out_dir / f"cgm_run_{ts}_{bb.run_id}.json"
    path.write_text(json.dumps(payload, indent=2, default=str), encoding="utf-8")
    return path


def save_trace(bb: BatchBlackboard, deps, collector: TraceCollector, out_dir: Path) -> Path:
    ts = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S")
    return dump_trace(
        collector,
        out_dir / f"cgm_full_trace_{ts}_{bb.run_id}.json",
        run_id=bb.run_id,
        engine_name=bb.engine_name,
        modality=bb.modality,
        user_query=bb.user_query,
        generated_at=datetime.now(timezone.utc).isoformat(),
        config_snapshot={
            "models": dict(deps.settings.models),
            "temperatures": dict(deps.settings.temperatures),
            "max_iterations": dict(deps.settings.max_iterations),
            "default_model": deps.settings.default_model,
            "n_candidates": deps.settings.batch.n_candidates,
        },
    )


# ════════════════════════════════════════════════════════════════════
# Main
# ════════════════════════════════════════════════════════════════════


async def main() -> int:
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )

    deps, config = load_deps()
    deps.settings.batch.n_candidates = N_CANDIDATES
    web_cfg = web_config_from(config)

    # Arm tracing BEFORE any sub-agent runs.
    collector = enable_tracing(deps)

    workspace = Path(deps.workspace)
    bb = BatchBlackboard(
        run_id=new_run_id(),
        engine_name="",
        user_query=USER_QUERY,
        modality=MODALITY,
        workspace=workspace,
    )
    bb.persist()

    banner(f"Batch run {bb.run_id} — N={N_CANDIDATES} CGM/mgipsim candidates (full pipeline)")
    print(f"workspace      : {workspace}")
    print(f"query          : {USER_QUERY}")
    print(f"simulated dir  : {SIMULATED_DIR}")

    # Stage 1
    run_resolve(bb)
    bb.persist()
    report_resolve(bb)

    # Stage 2
    await run_prime_knowledge(deps, bb, web_config=web_cfg)
    report_primer(bb)

    # Stage 3
    await run_bank_synth(deps, bb)
    report_bank_synth(bb)

    # Stage 4
    run_sample(deps, bb, seed=None)
    report_sample(bb)

    # Stage 5
    run_prune_local(deps, bb)
    report_prune(bb)

    # Stage 6
    await run_filter_realism(deps, bb)
    report_filter(bb)

    # Stage 7
    await run_finalize(deps, bb)
    report_finalize(bb)

    # Stage 8 — engine execute → simulated time-series on disk
    SIMULATED_DIR.mkdir(parents=True, exist_ok=True)
    await run_execute_persist(
        deps,
        bb,
        output_dir=str(SIMULATED_DIR),
        output_format=OUTPUT_FORMAT,
    )
    report_execute(bb)

    # ── Save run manifest (params + simulated output paths) ─────────
    manifest_path = save_run_manifest(bb, OUTPUT_DIR)
    trace_path = save_trace(bb, deps, collector, OUTPUT_DIR)

    banner("Summary")
    executed = [c for c in bb.candidates if c.status == "executed"]
    finalized = [c for c in bb.candidates if c.status == "finalized"]
    print(f"engine          : {bb.engine_name}")
    print(f"total sampled   : {len(bb.candidates)}")
    print(f"executed        : {len(executed)}")
    print(f"finalized only  : {len(finalized)}")
    print(f"execute_failed  : {sum(1 for c in bb.candidates if c.status == 'execute_failed')}")
    print(f"finalize_failed : {sum(1 for c in bb.candidates if c.status == 'finalize_failed')}")
    print(f"filter_rejected : {sum(1 for c in bb.candidates if c.status == 'filter_rejected')}")
    print(f"pruned_local    : {sum(1 for c in bb.candidates if c.status == 'pruned_local')}")
    print(f"invalid         : {sum(1 for c in bb.candidates if c.status == 'invalid')}")
    print(f"\nblackboard      : {bb.file}")
    print(f"simulated data  : {SIMULATED_DIR}")
    print(f"run manifest    : {manifest_path}")
    print(f"trace           : {trace_path}")
    return 0 if executed else 1


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
