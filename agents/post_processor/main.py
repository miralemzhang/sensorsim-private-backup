"""CLI entry point for the post-simulation processing agent.

Usage:
    # One-shot processing
    python -m agents.post_processor process \
        --input test/pulse_results/athlete_hiit/simulation_result.json \
        --narrative "28yo male athlete, HIIT training session" \
        --output processed/athlete_hiit_realistic.npz

    # Interactive refinement
    python -m agents.post_processor interactive \
        --input test/pulse_results/athlete_hiit/simulation_result.json

    # Batch processing
    python -m agents.post_processor batch \
        --input-dir test/pulse_results/ \
        --output-dir processed/
"""

from __future__ import annotations

import argparse
import asyncio
import json
import logging
import sys
from pathlib import Path

from agents.post_processor.agent.loop import PostProcessorAgent
from agents.post_processor.config.schema import Config

logger = logging.getLogger(__name__)


def _find_config() -> Path:
    """Find config file: root unified config first, then agent-local fallback."""
    candidates = [
        Path("config.yaml"),                            # SensorSim root (unified)
        Path("agents/post_processor/config.yaml"),      # agent-local fallback
        Path(__file__).parent / "config.yaml",
    ]
    for c in candidates:
        if c.exists():
            return c
    return candidates[0]


def _load_config(args: argparse.Namespace) -> Config:
    """Load config and apply post_processor-specific overrides."""
    config_path = args.config or _find_config()
    config = Config.from_yaml(config_path) if Path(config_path).exists() else Config()
    return config.for_agent("post_processor")


async def cmd_process(args: argparse.Namespace) -> None:
    """One-shot processing of a simulation file."""
    config = _load_config(args)

    agent = PostProcessorAgent(config)

    params = None
    if args.params:
        params = json.loads(args.params)

    try:
        result = await agent.process(
            simulation_path=args.input,
            narrative=args.narrative,
            parameters=params,
            session_key=args.session or "cli:process",
            output_path=args.output,
        )

        print(f"\nProcessing complete.")
        if result.output_path:
            print(f"Output saved to: {result.output_path}")
        print(f"Modifications applied: {len(result.modifications)}")
        print(f"Tools used: {', '.join(set(result.tools_used))}")
        print(f"\nRealism Report:\n{result.realism_report}")
    finally:
        await agent.close()


async def cmd_interactive(args: argparse.Namespace) -> None:
    """Interactive mode for iterative refinement."""
    config = _load_config(args)

    agent = PostProcessorAgent(config)

    # If input file provided, load it first
    if args.input:
        print(f"Loading simulation: {args.input}")
        result = await agent.process(
            simulation_path=args.input,
            narrative=args.narrative,
            session_key="cli:interactive",
        )
        print(f"Initial processing complete. {len(result.modifications)} modifications applied.")
        print("Entering interactive mode for further refinement...\n")

    try:
        await agent.interactive(session_key="cli:interactive")
    finally:
        await agent.close()


async def cmd_batch(args: argparse.Namespace) -> None:
    """Batch process all simulation files in a directory."""
    config = _load_config(args)

    agent = PostProcessorAgent(config)
    input_dir = Path(args.input_dir)
    output_dir = Path(args.output_dir)
    output_dir.mkdir(parents=True, exist_ok=True)

    # Find all simulation files
    patterns = ["*.npz", "*.json"]
    files = []
    for pattern in patterns:
        files.extend(input_dir.rglob(pattern))

    # Filter out non-simulation JSON files
    files = [f for f in files if f.name not in ("config.yaml", "config.json")]

    print(f"Found {len(files)} simulation files in {input_dir}")

    try:
        for i, sim_file in enumerate(files, 1):
            rel = sim_file.relative_to(input_dir)
            output_path = output_dir / rel.with_suffix(".npz")
            output_path.parent.mkdir(parents=True, exist_ok=True)

            print(f"\n[{i}/{len(files)}] Processing: {sim_file}")
            try:
                result = await agent.process(
                    simulation_path=str(sim_file),
                    session_key=f"batch:{rel}",
                    output_path=str(output_path),
                )
                print(f"  -> {len(result.modifications)} modifications, saved to {result.output_path or output_path}")
            except Exception as e:
                print(f"  -> ERROR: {e}")
    finally:
        await agent.close()

    print(f"\nBatch processing complete.")


def main() -> None:
    # Load .env at the very top of the CLI entry point so every
    # downstream component (litellm, provider registry, etc.) can
    # read credentials from environment variables.
    from agents.post_processor.config.loader import load_dotenv
    load_dotenv()

    parser = argparse.ArgumentParser(
        description="SensorSim Post-Simulation Processing Agent",
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument("--config", type=str, help="Path to config.yaml")
    parser.add_argument("--verbose", "-v", action="store_true", help="Enable verbose logging")

    subparsers = parser.add_subparsers(dest="command", help="Available commands")

    # process command
    p_process = subparsers.add_parser("process", help="Process a single simulation file")
    p_process.add_argument("--input", "-i", required=True, help="Input simulation file (.npz or .json)")
    p_process.add_argument("--output", "-o", help="Output file path")
    p_process.add_argument("--narrative", "-n", help="Simulation scenario description")
    p_process.add_argument("--params", "-p", help="JSON string of simulation parameters")
    p_process.add_argument("--session", help="Session key for persistence")

    # interactive command
    p_interactive = subparsers.add_parser("interactive", help="Interactive refinement mode")
    p_interactive.add_argument("--input", "-i", help="Optional: pre-load a simulation file")
    p_interactive.add_argument("--narrative", "-n", help="Simulation scenario description")

    # batch command
    p_batch = subparsers.add_parser("batch", help="Batch process a directory of simulations")
    p_batch.add_argument("--input-dir", required=True, help="Input directory with simulation files")
    p_batch.add_argument("--output-dir", required=True, help="Output directory for processed files")

    args = parser.parse_args()

    if args.verbose:
        logging.basicConfig(level=logging.DEBUG, format="%(asctime)s %(name)s %(levelname)s: %(message)s")
    else:
        logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s: %(message)s")

    if not args.command:
        parser.print_help()
        sys.exit(1)

    cmd_map = {
        "process": cmd_process,
        "interactive": cmd_interactive,
        "batch": cmd_batch,
    }

    asyncio.run(cmd_map[args.command](args))


if __name__ == "__main__":
    main()
