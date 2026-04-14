"""CLI entry point for the simulator agent.

Usage:
    # Generate a simulation
    python -m agents.simulator generate \
        --modality ecg_vitals \
        --channels ecg_lead3 heart_rate spo2 \
        --query "65yo male with moderate COPD, 6-minute walk test" \
        --output-dir simulated_result/

    # Interactive mode
    python -m agents.simulator interactive

    # Generate + post-process pipeline
    python -m agents.simulator pipeline \
        --modality ecg_vitals \
        --query "28yo male athlete, HIIT training session" \
        --output-dir processed/
"""

from __future__ import annotations

import argparse
import asyncio
import logging
import sys
from pathlib import Path

from agents.simulator.agent.loop import SimulatorAgent
from agents.post_processor.config.schema import Config

logger = logging.getLogger(__name__)


def _find_config() -> Path:
    """Find config file: root unified config first, then agent-local fallback."""
    candidates = [
        Path("config.yaml"),                        # SensorSim root (unified)
        Path("agents/simulator/config.yaml"),       # agent-local fallback
        Path(__file__).parent / "config.yaml",
    ]
    for c in candidates:
        if c.exists():
            return c
    return candidates[0]


def _load_config(args: argparse.Namespace) -> Config:
    """Load config and apply simulator-specific overrides."""
    config_path = args.config or _find_config()
    config = Config.from_yaml(config_path) if Path(config_path).exists() else Config()
    config = config.for_agent("simulator")
    # Ensure workspace is set even if not in config
    if not config.agents.defaults.workspace or config.agents.defaults.workspace == "agents/post_processor/workspace":
        config.agents.defaults.workspace = str(Path(__file__).parent / "workspace")
    return config


async def cmd_generate(args: argparse.Namespace) -> None:
    """Generate a simulation with narrative and parameters."""
    config = _load_config(args)

    agent = SimulatorAgent(config)

    channels = args.channels if hasattr(args, "channels") and args.channels else None

    try:
        result = await agent.simulate(
            modality=args.modality,
            channels=channels,
            user_query=args.query or "",
            session_key=args.session or "cli:generate",
            output_dir=args.output_dir,
            output_format=args.format or "json",
        )

        print(f"\nSimulation complete.")
        if result.output_path:
            print(f"Output saved to: {result.output_path}")
        print(f"Engine: {result.engine_name}")
        print(f"Reflection: {'PASSED' if result.reflection_passed else 'FAILED'}")
        print(f"Tools used: {', '.join(set(result.tools_used))}")
        print(f"\nNarrative:\n{result.narrative[:500]}")
        if result.agent_response:
            print(f"\nAgent summary:\n{result.agent_response[:500]}")
    finally:
        await agent.close()


async def cmd_interactive(args: argparse.Namespace) -> None:
    """Interactive simulation mode."""
    config = _load_config(args)

    agent = SimulatorAgent(config)
    try:
        await agent.interactive(session_key="cli:interactive")
    finally:
        await agent.close()


async def cmd_pipeline(args: argparse.Namespace) -> None:
    """Generate simulation then post-process it."""
    sim_config = _load_config(args)

    channels = args.channels if hasattr(args, "channels") and args.channels else None
    output_dir = args.output_dir or "simulated_result"

    # Step 1: Generate simulation
    sim_agent = SimulatorAgent(sim_config)
    try:
        print("=== Step 1: Generating simulation ===")
        sim_result = await sim_agent.simulate(
            modality=args.modality,
            channels=channels,
            user_query=args.query or "",
            session_key="cli:pipeline:simulate",
            output_dir=output_dir,
            output_format="json",
        )

        if not sim_result.output_path:
            print("Error: Simulation did not produce output file.")
            return

        print(f"Simulation saved to: {sim_result.output_path}")
        print(f"Engine: {sim_result.engine_name}")
    finally:
        await sim_agent.close()

    # Step 2: Post-process
    print("\n=== Step 2: Post-processing for realism ===")
    from agents.post_processor.agent.loop import PostProcessorAgent

    # Reuse the same root config, resolve for post_processor
    config_path = args.config or _find_config()
    pp_config = Config.from_yaml(config_path) if Path(config_path).exists() else Config()
    pp_config = pp_config.for_agent("post_processor")

    pp_agent = PostProcessorAgent(pp_config)
    try:
        proc_result = await pp_agent.process(
            simulation_path=sim_result.output_path,
            narrative=sim_result.narrative,
            parameters=sim_result.params_used,
            session_key="cli:pipeline:postprocess",
            output_path=str(Path(output_dir) / "processed" / Path(sim_result.output_path).name),
        )

        print(f"\nPost-processing complete.")
        if proc_result.output_path:
            print(f"Processed output: {proc_result.output_path}")
        print(f"Modifications: {len(proc_result.modifications)}")
        print(f"Tools used: {', '.join(set(proc_result.tools_used))}")
    finally:
        await pp_agent.close()


def main() -> None:
    from agents.post_processor.config.loader import load_dotenv
    load_dotenv()

    parser = argparse.ArgumentParser(
        description="SensorSim Simulation Agent",
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument("--config", type=str, help="Path to config.yaml")
    parser.add_argument("--verbose", "-v", action="store_true", help="Enable verbose logging")

    subparsers = parser.add_subparsers(dest="command", help="Available commands")

    # generate command
    p_gen = subparsers.add_parser("generate", help="Generate a simulation")
    p_gen.add_argument("--modality", "-m", required=True,
                       choices=["cgm", "emg", "ecg_vitals"],
                       help="Simulation modality")
    p_gen.add_argument("--channels", "-c", nargs="+", help="Specific channels to simulate")
    p_gen.add_argument("--query", "-q", help="Free-form scenario description")
    p_gen.add_argument("--output-dir", "-o", default="simulated_result/",
                       help="Output directory for simulation results")
    p_gen.add_argument("--format", "-f", choices=["json", "npz"], default="json",
                       help="Output format")
    p_gen.add_argument("--session", help="Session key for persistence")

    # interactive command
    p_int = subparsers.add_parser("interactive", help="Interactive simulation mode")

    # pipeline command
    p_pipe = subparsers.add_parser("pipeline", help="Generate + post-process pipeline")
    p_pipe.add_argument("--modality", "-m", required=True,
                        choices=["cgm", "emg", "ecg_vitals"],
                        help="Simulation modality")
    p_pipe.add_argument("--channels", "-c", nargs="+", help="Specific channels to simulate")
    p_pipe.add_argument("--query", "-q", help="Free-form scenario description")
    p_pipe.add_argument("--output-dir", "-o", default="simulated_result/",
                        help="Output directory")

    args = parser.parse_args()

    if args.verbose:
        logging.basicConfig(level=logging.DEBUG, format="%(asctime)s %(name)s %(levelname)s: %(message)s")
    else:
        logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s: %(message)s")

    if not args.command:
        parser.print_help()
        sys.exit(1)

    cmd_map = {
        "generate": cmd_generate,
        "interactive": cmd_interactive,
        "pipeline": cmd_pipeline,
    }

    asyncio.run(cmd_map[args.command](args))


if __name__ == "__main__":
    main()
