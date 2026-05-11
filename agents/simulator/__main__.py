"""CLI entry point for the batch-sampler simulator.

Usage:

    uv run python -m agents.simulator generate \\
        --modality ecg_vitals \\
        --query "65yo male with moderate COPD, 6-minute walk test" \\
        --n 10

Engine output and params_history default to
``<shared_output_root>/<engine_dir>/simulator/{raw_signal,params_history}``
(see ``agents.simulator.shared_output_root`` in config.yaml). Pass
``--output-dir`` to override only the raw-signal directory.
"""

from __future__ import annotations

import argparse
import asyncio
import logging
import sys
from pathlib import Path

from agents.simulator.config import load_deps, web_config_from
from agents.simulator.orchestrator import run_batch
from agents.simulator.tracing import _now_iso, dump_trace, enable_tracing


def _build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="agents.simulator",
        description="Batch-sampling simulator — generate N synthetic traces per query.",
    )
    sub = p.add_subparsers(dest="cmd", required=True)

    gen = sub.add_parser("generate", help="Run the 8-stage batch pipeline.")
    gen.add_argument("--modality", required=True,
                     help="e.g. ecg_vitals, cgm, emg, imu, household_activity")
    gen.add_argument("--query", default="",
                     help="Natural-language scenario description.")
    gen.add_argument("--n", type=int, default=None,
                     help="Override batch.n_candidates from config.")
    gen.add_argument("--output-dir", default=None,
                     help="Override raw-signal output directory. Default: "
                          "<shared_output_root>/<engine_dir>/simulator/raw_signal/.")
    gen.add_argument("--format", choices=["json", "npz"], default="json")
    gen.add_argument("--seed", type=int, default=None,
                     help="Optional sampling RNG seed for reproducibility.")
    gen.add_argument("--config", default=None,
                     help="Path to config.yaml (default: repo root config.yaml).")
    gen.add_argument("-v", "--verbose", action="count", default=0,
                     help="-v for INFO, -vv for DEBUG.")
    gen.add_argument("--trace", action="store_true",
                     help="Capture LLM/tool traces; writes trace.json next to blackboard.json.")
    gen.add_argument("--trace-output", default=None,
                     help="Override trace.json path (default: <workspace>/runs/<run_id>/trace.json).")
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


async def _cmd_generate(args: argparse.Namespace) -> int:
    deps, config = load_deps(args.config)
    if args.n is not None:
        deps.settings.batch.n_candidates = max(1, args.n)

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
        )
    except Exception as exc:
        logging.getLogger(__name__).exception("Batch run failed.")
        print(f"ERROR: {exc}", file=sys.stderr)
        return 2

    trace_path: Path | None = None
    if collector is not None:
        trace_path = (
            Path(args.trace_output)
            if args.trace_output
            else Path(result.blackboard_path).parent / "trace.json"
        )
        dump_trace(
            collector,
            trace_path,
            run_id=result.run_id,
            engine_name=result.engine_name,
            modality=args.modality,
            user_query=args.query or "",
            generated_at=_now_iso(),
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
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
