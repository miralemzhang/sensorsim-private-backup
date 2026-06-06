"""CLI for the deterministic fixed post-processing pipelines.

Commands:
    run     Process a single simulator output file.
    batch   Process every .json/.npz file under a directory.
    list    List registered engines and (optionally) an engine's recipe.

Examples:
    python -m agents.post_processor.fixed_pipeline run \
        -i test/e2e_output/mgipsim/engine_output.json \
        -o processed/mgipsim_cgm.npz --seed 42

    python -m agents.post_processor.fixed_pipeline list --engine mgipsim
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

from agents.post_processor.fixed_pipeline import (
    available_engines,
    detect_engine,
    get_pipeline,
    process_file,
)
from agents.post_processor.fixed_pipeline.core import io


def _cmd_run(args: argparse.Namespace) -> int:
    result = process_file(
        input_path=args.input,
        output_path=args.output,
        engine=args.engine,
        master_seed=args.seed,
        save_format=args.format,
        include_original=not args.no_original,
    )
    print(result.text_report())
    return 0


def _cmd_batch(args: argparse.Namespace) -> int:
    in_dir = Path(args.input_dir)
    out_dir = Path(args.output_dir)
    out_dir.mkdir(parents=True, exist_ok=True)

    files = sorted(
        f for pat in ("*.json", "*.npz") for f in in_dir.rglob(pat)
        if f.name not in ("config.json", "config.yaml")
    )
    print(f"Found {len(files)} simulation files under {in_dir}")
    ok = 0
    for i, f in enumerate(files, 1):
        rel = f.relative_to(in_dir)
        suffix = ".npz" if args.format in ("npz", "both") else ".json"
        out_path = out_dir / rel.with_suffix(suffix)
        out_path.parent.mkdir(parents=True, exist_ok=True)
        print(f"[{i}/{len(files)}] {rel}")
        try:
            result = process_file(
                input_path=str(f),
                output_path=str(out_path),
                engine=args.engine,
                master_seed=args.seed,
                save_format=args.format,
                include_original=not args.no_original,
            )
            print(f"    {len(result.steps_applied)} step-applications -> {result.output_path}")
            ok += 1
        except Exception as exc:  # noqa: BLE001 - surface per-file errors, continue
            print(f"    ERROR: {exc}")
    print(f"Done: {ok}/{len(files)} succeeded.")
    return 0 if ok == len(files) else 1


def _cmd_list(args: argparse.Namespace) -> int:
    if args.engine:
        print(get_pipeline(args.engine).recipe_catalog())
    else:
        print("Registered engines:")
        for name in available_engines():
            p = get_pipeline(name)
            print(f"  {name}: {p.description}  (targets: {', '.join(p.target_signal_types)})")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="fixed_pipeline",
        description="Deterministic post-processing of simulator output (no LLM).",
    )
    sub = parser.add_subparsers(dest="command")

    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--engine", "-e", default=None,
                        help="Engine name (default: auto-detect). See `list`.")
    common.add_argument("--seed", type=int, default=42, help="Master seed (default 42).")
    common.add_argument("--format", choices=["npz", "json", "both"], default="npz",
                        help="Output format (default npz).")
    common.add_argument("--no-original", action="store_true",
                        help="Do not store the pre-processing signal in the output.")

    p_run = sub.add_parser("run", parents=[common], help="Process one file.")
    p_run.add_argument("--input", "-i", required=True, help="Input .json/.npz file.")
    p_run.add_argument("--output", "-o", default=None, help="Output file path.")
    p_run.set_defaults(func=_cmd_run)

    p_batch = sub.add_parser("batch", parents=[common], help="Process a directory.")
    p_batch.add_argument("--input-dir", required=True)
    p_batch.add_argument("--output-dir", required=True)
    p_batch.set_defaults(func=_cmd_batch)

    p_list = sub.add_parser("list", help="List engines or show an engine recipe.")
    p_list.add_argument("--engine", "-e", default=None)
    p_list.set_defaults(func=_cmd_list)

    args = parser.parse_args(argv)
    if not getattr(args, "command", None):
        parser.print_help()
        return 1
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())
