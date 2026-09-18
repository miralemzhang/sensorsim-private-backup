"""CLI entry point for the batch-sampler simulator.

Usage:

    # Once per job: prime memory (web research) + consolidate it.
    uv run python -m agents.simulator prime \\
        --modality ecg_vitals \\
        --query "65yo male with moderate COPD, 6-minute walk test"

    # Per batch (no primer LLM call when --skip-primer is given).
    uv run python -m agents.simulator generate \\
        --modality ecg_vitals \\
        --query "65yo male with moderate COPD, 6-minute walk test" \\
        --n 10 --skip-primer

Engine output and params_history default to
``<shared_output_root>/<engine_dir>/simulator/{raw_signal,params_history}``
(see ``agents.simulator.shared_output_root`` in config.yaml). Pass
``--output-dir`` to override only the raw-signal directory.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import logging
import sys
from pathlib import Path

from agents.simulator.config import load_deps, web_config_from
from agents.simulator.orchestrator import run_batch, run_prime
from agents.simulator.pipeline.prime_knowledge import NotPrimedError
from agents.simulator.tracing import _now_iso, dump_trace, enable_tracing


def _add_common(p: argparse.ArgumentParser) -> None:
    p.add_argument("--modality", required=True,
                   help="e.g. ecg_vitals, cgm, emg, imu, household_activity")
    p.add_argument("--query", default="",
                   help="Natural-language scenario description.")
    p.add_argument("--config", default=None,
                   help="Path to config.yaml (default: repo root config.yaml).")
    p.add_argument("-v", "--verbose", action="count", default=0,
                   help="-v for INFO, -vv for DEBUG.")
    p.add_argument("--trace", action="store_true",
                   help="Capture LLM/tool traces; writes trace.json next to blackboard.json.")
    p.add_argument("--trace-output", default=None,
                   help="Override trace.json path (default: <workspace>/runs/<run_id>/trace.json).")


def _build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="agents.simulator",
        description="Batch-sampling simulator — generate N synthetic traces per query.",
    )
    sub = p.add_subparsers(dest="cmd", required=True)

    pr = sub.add_parser("prime", help="Run Stage 1-2 only (primer + memory consolidation). Once per job.")
    _add_common(pr)
    pr.add_argument("--force-consolidation", action="store_true",
                    help="Rebuild MEMORY.compiled.md even if MEMORY.md is unchanged.")

    gen = sub.add_parser("generate", help="Run the 8-stage batch pipeline.")
    _add_common(gen)
    gen.add_argument("--n", type=int, default=None,
                     help="Override batch.n_candidates from config.")
    gen.add_argument("--output-dir", default=None,
                     help="Override raw-signal output directory. Default: "
                          "<shared_output_root>/<engine_dir>/simulator/raw_signal/.")
    gen.add_argument("--format", choices=["json", "npz", "npz_json"], default="json",
                     help="npz_json: arrays in <name>.npz, metadata + params in "
                          "<name>.json with array fields replaced by the npz file name.")
    gen.add_argument("--seed", type=int, default=None,
                     help="Optional sampling RNG seed for reproducibility.")
    gen.add_argument("--skip-primer", action="store_true",
                     help="Skip Stage 2 LLM work (primer + consolidation); use the "
                          "compiled memory produced by a previous `prime`.")
    gen.add_argument("--allow-unprimed", action="store_true",
                     help="With --skip-primer: proceed even if no `prime` was run for this "
                          "exact query (otherwise the batch refuses to start).")
    gen.add_argument("--narrator", dest="narrator", action="store_true", default=None,
                     help="Enable Stage 7b narration (overrides batch.narrator_enabled).")
    gen.add_argument("--no-narrator", dest="narrator", action="store_false",
                     help="Disable Stage 7b narration.")
    gen.add_argument("--filter-concurrency", type=int, default=None,
                     help="Override batch.filter_concurrency.")
    gen.add_argument("--finalize-concurrency", type=int, default=None,
                     help="Override batch.finalize_concurrency.")
    gen.add_argument("--execute-concurrency", type=int, default=None,
                     help="Override batch.execute_concurrency.")
    return p


def _configure_logging(verbose: int) -> None:
    level = logging.WARNING
    if verbose == 1:
        level = logging.INFO
    elif verbose >= 2:
        level = logging.DEBUG
    logging.basicConfig(
        level=level,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )


def _dump_trace_if_any(collector, args, *, blackboard_path: str, run_id: str,
                       engine_name: str) -> Path | None:
    if collector is None:
        return None
    trace_path = (
        Path(args.trace_output)
        if args.trace_output
        else Path(blackboard_path).parent / "trace.json"
    )
    dump_trace(
        collector,
        trace_path,
        run_id=run_id,
        engine_name=engine_name,
        modality=args.modality,
        user_query=args.query or "",
        generated_at=_now_iso(),
    )
    return trace_path


async def _cmd_prime(args: argparse.Namespace) -> int:
    deps, config = load_deps(args.config)
    web_cfg = web_config_from(config)
    collector = enable_tracing(deps) if args.trace else None
    try:
        result = await run_prime(
            deps,
            modality=args.modality,
            user_query=args.query or "",
            web_config=web_cfg,
            force_consolidation=args.force_consolidation,
        )
    except Exception as exc:
        logging.getLogger(__name__).exception("Prime failed.")
        print(f"ERROR: {exc}", file=sys.stderr)
        return 2
    trace_path = _dump_trace_if_any(
        collector, args, blackboard_path=result.blackboard_path,
        run_id=result.run_id, engine_name=result.engine_name,
    )
    print(f"\nPrime {result.run_id} complete.")
    print(f"  engine:         {result.engine_name}")
    print(f"  primer:         committed={result.primer.get('committed')} "
          f"tool_calls={len(result.primer.get('tool_calls') or [])} "
          f"error={result.primer.get('error')}")
    print(f"  verification:   {json.dumps(result.verification, default=str)}")
    print(f"  consolidation:  {json.dumps(result.consolidation, default=str)}")
    print(f"  memory:         source={result.memory_source} chars={result.memory_chars}")
    print(f"  blackboard:     {result.blackboard_path}")
    if trace_path is not None:
        print(f"  trace:          {trace_path}")
    # Exit status reflects the compiled memory the batches will read: the
    # primer is fail-open by design (a non-commit only means no new facts),
    # but a consolidation with failed groups / errors leaves raw sections in
    # the compiled view and is reported as 1 so the job log shows it.
    cons = result.consolidation
    if cons.get("error"):
        return 1
    if not cons.get("skipped") and cons.get("failed", 0):
        return 1
    return 0


async def _cmd_generate(args: argparse.Namespace) -> int:
    deps, config = load_deps(args.config)
    batch = deps.settings.batch
    if args.n is not None:
        batch.n_candidates = max(1, args.n)
    if args.narrator is not None:
        batch.narrator_enabled = bool(args.narrator)
    if args.filter_concurrency is not None:
        batch.filter_concurrency = max(1, args.filter_concurrency)
    if args.finalize_concurrency is not None:
        batch.finalize_concurrency = max(1, args.finalize_concurrency)
    if args.execute_concurrency is not None:
        batch.execute_concurrency = max(1, args.execute_concurrency)

    web_cfg = web_config_from(config)

    collector = enable_tracing(deps) if args.trace else None

    try:
        result = await run_batch(
            deps,
            modality=args.modality,
            user_query=args.query or "",
            web_config=web_cfg,
            output_dir=args.output_dir,
            output_format=args.format,
            sampling_seed=args.seed,
            skip_primer=args.skip_primer,
            allow_unprimed=args.allow_unprimed,
        )
    except NotPrimedError as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 3
    except Exception as exc:
        logging.getLogger(__name__).exception("Batch run failed.")
        print(f"ERROR: {exc}", file=sys.stderr)
        return 2

    trace_path = _dump_trace_if_any(
        collector, args, blackboard_path=result.blackboard_path,
        run_id=result.run_id, engine_name=result.engine_name,
    )

    print(f"\nBatch {result.run_id} complete.")
    print(f"  engine:            {result.engine_name}")
    print(f"  candidates (total): {result.n_candidates}")
    print(f"  succeeded:          {result.succeeded_count}")
    print(f"  failed:             {result.failed_count}")
    print(f"  blackboard:         {result.blackboard_path}")
    if trace_path is not None:
        print(f"  trace:              {trace_path}")
    print()
    for c in result.executed_candidates:
        narrative_preview = (c.narrative or "").strip().replace("\n", " ")
        if len(narrative_preview) > 120:
            narrative_preview = narrative_preview[:117] + "..."
        print(f"  [{c.index:>2}] {c.output_path}")
        if narrative_preview:
            print(f"       {narrative_preview}")
    return 0 if result.succeeded_count > 0 else 1


def main(argv: list[str] | None = None) -> int:
    args = _build_parser().parse_args(argv)
    _configure_logging(getattr(args, "verbose", 0))
    if args.cmd == "generate":
        return asyncio.run(_cmd_generate(args))
    if args.cmd == "prime":
        return asyncio.run(_cmd_prime(args))
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
