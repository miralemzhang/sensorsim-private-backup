#!/usr/bin/env python
"""Full pipeline: LLM narrative -> agent-generated VirtualHome script
-> evolving graph execution -> sensorization -> timeline plot + summary.

Usage:
    python demo_household_pipeline.py                         # default narrative
    python demo_household_pipeline.py --query "..."           # custom narrative
    python demo_household_pipeline.py --start-time 08:00      # plot wall-clock start (HH:MM)

Requires an LLM API key in .env (ANTHROPIC_API_KEY by default; see .env.example).
"""

from __future__ import annotations

import argparse
import asyncio
import json
import logging
import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

OUTPUT_DIR = PROJECT_ROOT / "simulated_result"
OUTPUT_DIR.mkdir(parents=True, exist_ok=True)

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s: %(message)s")
logger = logging.getLogger(__name__)


DEFAULT_QUERY = (
    "An elderly person living alone wakes up at 8 a.m. and makes their morning coffee. "
    "They walk into the kitchen, open the fridge to take out milk, close it, switch on "
    "the kettle, then open the cabinet to grab a cup. After making coffee they walk to "
    "the living room, switch on the TV, and sit down to watch the morning news for a few "
    "minutes. Generate a household_activity simulation for this routine and emit motion, "
    "door, and appliance sensor traces."
)


def _parse_clock(s: str) -> float:
    """Parse 'HH:MM' or 'HH:MM:SS' into seconds-since-midnight."""
    parts = [int(p) for p in s.split(":")]
    while len(parts) < 3:
        parts.append(0)
    h, m, sec = parts[:3]
    return h * 3600 + m * 60 + sec


async def run_agent_pipeline(query: str, output_dir: Path) -> tuple[Path, dict]:
    """Drive the engine end-to-end through SimulatorAgent (LLM-driven)."""
    from agents.post_processor.config.loader import load_dotenv
    load_dotenv()

    from agents.post_processor.config.schema import Config
    from agents.simulator.agent.loop import SimulatorAgent

    config_path = PROJECT_ROOT / "config.yaml"
    root_config = Config.from_yaml(config_path) if config_path.exists() else Config()
    sim_config = root_config.for_agent("simulator")
    agent = SimulatorAgent(sim_config)
    # The 8-step simulator workflow (load_history -> read_schema -> [research] ->
    # narrative -> params -> reflect -> run -> save_record) needs more than the
    # config.yaml default of 5 iterations to reach run_engine.
    agent.max_iterations = max(agent.max_iterations, 20)

    try:
        out = await agent.simulate(
            modality="household_activity",
            user_query=query,
            session_key="demo:household:full-pipeline",
            output_dir=str(output_dir),
            output_format="json",
        )
    finally:
        await agent.close()

    if not out.output_path:
        raise RuntimeError("SimulatorAgent produced no output_path.")

    info = {
        "narrative": out.narrative,
        "script": out.params_used.get("script", []),
        "params_used": out.params_used,
        "engine": out.engine_name,
        "reflection_passed": out.reflection_passed,
        "tools_used": list(set(out.tools_used)),
    }
    return Path(out.output_path), info


def _print_run_header(info: dict, json_path: Path) -> None:
    print()
    print("=" * 70)
    print("VirtualHome household-activity pipeline")
    print("=" * 70)
    print(f"  Engine:           {info['engine']}")
    print(f"  Reflection:       {'PASSED' if info['reflection_passed'] else 'FAILED'}")
    print(f"  Tools used:       {', '.join(sorted(info['tools_used']))}")
    print(f"  Output JSON:      {json_path}")
    print()
    print("  Narrative (first 400 chars):")
    print(f"    {info.get('narrative', '')[:400]}")
    print()
    print("  Script generated:")
    for line in info.get("script", []):
        print(f"    {line}")
    print()


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--query", type=str, default=None,
                        help="Narrative for the agent (defaults to a morning-coffee routine).")
    parser.add_argument("--start-time", type=str, default="08:00",
                        help="Wall-clock start time used by the timeline plot (HH:MM).")
    args = parser.parse_args()

    query = args.query or DEFAULT_QUERY
    json_path, info = asyncio.run(run_agent_pipeline(query, OUTPUT_DIR))

    _print_run_header(info, json_path)

    from engines.virtualhome.visualization import (
        generate_summary,
        plot_timeline,
        print_summary,
        trace_from_json,
    )

    trace = trace_from_json(json_path)
    summary = generate_summary(trace, label="agent-driven")
    print_summary(summary)

    png_path = json_path.with_suffix(".png")
    plot_timeline(
        trace,
        output_path=png_path,
        title="Ambient Sensor Observations -- agent-driven",
        time_offset_s=_parse_clock(args.start_time),
    )

    summary_path = json_path.with_name(json_path.stem + "_summary.json")
    with open(summary_path, "w", encoding="utf-8") as f:
        json.dump(summary, f, indent=2, default=str)

    print()
    print(f"Wrote: {json_path}")
    print(f"Wrote: {png_path}")
    print(f"Wrote: {summary_path}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
