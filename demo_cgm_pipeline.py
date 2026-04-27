#!/usr/bin/env python
"""Demo: Full simulator → post-processor pipeline for 24h CGM data.

Generates a realistic 24-hour continuous glucose monitoring trace using:
1. SimulatorAgent  — LLM-driven narrative + parameter generation → MGIPSim engine
2. PostProcessorAgent — realism enhancement (noise, drift, dynamics)

Saves both outputs and produces comparison visualisations.

Usage:
    python demo_cgm_pipeline.py
"""

from __future__ import annotations

import asyncio
import json
import logging
import sys
from pathlib import Path

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
import numpy as np

# ── Project setup ─────────────────────────────────────────────────────
PROJECT_ROOT = Path(__file__).resolve().parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

OUTPUT_DIR = PROJECT_ROOT / "outputs"
OUTPUT_DIR.mkdir(parents=True, exist_ok=True)

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)s: %(message)s",
)
logger = logging.getLogger(__name__)


# ═══════════════════════════════════════════════════════════════════════
# Helpers
# ═══════════════════════════════════════════════════════════════════════

def load_cgm_from_json(path: str | Path) -> tuple[np.ndarray, np.ndarray]:
    """Load blood_glucose signal and time array from engine JSON output."""
    with open(path, "r", encoding="utf-8") as f:
        data = json.load(f)

    results = data.get("results", {})
    signals = results.get("signals", {})
    time_s = np.array(results.get("time_s", []), dtype=np.float64)

    # blood_glucose is the primary CGM signal from MGIPSim
    bg = signals.get("blood_glucose", [])
    if isinstance(bg, dict):
        bg = bg.get("values", bg.get("data", []))
    bg = np.array(bg, dtype=np.float64)

    return time_s, bg


def load_cgm_from_npz(path: str | Path) -> tuple[np.ndarray, np.ndarray]:
    """Load blood_glucose signal from post-processor NPZ output.

    If the NPZ doesn't include a ``time`` key (e.g., the workspace
    ``signals.npz`` written mid-pipeline before Reporter consolidates it),
    synthesize a 1-min-cadence time axis from the blood_glucose length so
    downstream plotting still works.
    """
    data = np.load(str(path), allow_pickle=True)
    bg = np.asarray(data.get("blood_glucose", np.array([])), dtype=float)
    time_raw = data.get("time", None)
    if time_raw is not None and len(time_raw) == len(bg):
        time = np.asarray(time_raw, dtype=float)
    else:
        # Synthesize time at 1-min cadence (the demo's canonical sampling rate).
        time = np.arange(len(bg), dtype=float) * 60.0
    data.close()
    return time, bg


def load_cgm(path: str | Path) -> tuple[np.ndarray, np.ndarray]:
    """Auto-detect format and load CGM data."""
    path = Path(path)
    if path.suffix == ".json":
        return load_cgm_from_json(path)
    elif path.suffix == ".npz":
        return load_cgm_from_npz(path)
    else:
        raise ValueError(f"Unsupported format: {path.suffix}")


def time_to_hours(time_s: np.ndarray) -> np.ndarray:
    """Convert seconds to hours for plotting."""
    return time_s / 3600.0


# ═══════════════════════════════════════════════════════════════════════
# Visualisation
# ═══════════════════════════════════════════════════════════════════════

_TARGET_LOW = 70    # mg/dL — hypoglycemia threshold
_TARGET_HIGH = 180  # mg/dL — hyperglycemia threshold


def _add_target_range(ax: plt.Axes) -> None:
    """Shade the 70–180 mg/dL target range."""
    ax.axhspan(_TARGET_LOW, _TARGET_HIGH, alpha=0.08, color="green", label="Target range (70–180)")
    ax.axhline(_TARGET_LOW, color="red", linewidth=0.6, linestyle="--", alpha=0.5)
    ax.axhline(_TARGET_HIGH, color="orange", linewidth=0.6, linestyle="--", alpha=0.5)


def plot_single(
    time_h: np.ndarray,
    bg: np.ndarray,
    title: str,
    save_path: Path,
    color: str = "#1f77b4",
) -> None:
    """Plot a single CGM trace."""
    fig, ax = plt.subplots(figsize=(14, 4.5))
    _add_target_range(ax)
    ax.plot(time_h, bg, color=color, linewidth=0.8, alpha=0.9)
    ax.set_xlabel("Time (hours)")
    ax.set_ylabel("Blood glucose (mg/dL)")
    ax.set_title(title)
    ax.set_xlim(time_h[0], time_h[-1])
    ax.legend(loc="upper right", fontsize=8)
    ax.grid(True, alpha=0.3)
    fig.tight_layout()
    fig.savefig(save_path, dpi=150)
    plt.close(fig)
    print(f"  Saved: {save_path}")


def plot_comparison(
    time_h_raw: np.ndarray,
    bg_raw: np.ndarray,
    time_h_proc: np.ndarray,
    bg_proc: np.ndarray,
    save_path: Path,
) -> None:
    """Overlay raw vs processed CGM for comparison."""
    fig, axes = plt.subplots(3, 1, figsize=(14, 12), sharex=True)

    # Panel 1: Raw (simulator)
    ax = axes[0]
    _add_target_range(ax)
    ax.plot(time_h_raw, bg_raw, color="#1f77b4", linewidth=0.8)
    ax.set_ylabel("BG (mg/dL)")
    ax.set_title("Simulator output (raw engine)")
    ax.legend(loc="upper right", fontsize=8)
    ax.grid(True, alpha=0.3)

    # Panel 2: Processed (post-processor)
    ax = axes[1]
    _add_target_range(ax)
    ax.plot(time_h_proc, bg_proc, color="#ff7f0e", linewidth=0.8)
    ax.set_ylabel("BG (mg/dL)")
    ax.set_title("Post-processor output (realism-enhanced)")
    ax.legend(loc="upper right", fontsize=8)
    ax.grid(True, alpha=0.3)

    # Panel 3: Overlay
    ax = axes[2]
    _add_target_range(ax)
    ax.plot(time_h_raw, bg_raw, color="#1f77b4", linewidth=0.8, alpha=0.7, label="Raw (simulator)")
    ax.plot(time_h_proc, bg_proc, color="#ff7f0e", linewidth=0.8, alpha=0.7, label="Processed (post-processor)")
    ax.set_xlabel("Time (hours)")
    ax.set_ylabel("BG (mg/dL)")
    ax.set_title("Overlay comparison")
    ax.legend(loc="upper right", fontsize=8)
    ax.grid(True, alpha=0.3)

    fig.tight_layout()
    fig.savefig(save_path, dpi=150)
    plt.close(fig)
    print(f"  Saved: {save_path}")


def print_stats(label: str, bg: np.ndarray) -> None:
    """Print clinical CGM statistics (NaN-safe for post-processor dropouts)."""
    valid = bg[~np.isnan(bg)]
    n_nan = int(np.sum(np.isnan(bg)))
    mean = float(np.nanmean(bg))
    std = float(np.nanstd(bg))
    tir = np.nanmean((valid >= _TARGET_LOW) & (valid <= _TARGET_HIGH)) * 100
    tbr = np.nanmean(valid < _TARGET_LOW) * 100
    tar = np.nanmean(valid > _TARGET_HIGH) * 100
    cv = (std / mean) * 100 if mean > 0 else 0

    print(f"\n  {label}:")
    print(f"    Mean:  {mean:.1f} mg/dL")
    print(f"    Std:   {std:.1f} mg/dL")
    print(f"    Range: [{np.nanmin(bg):.1f}, {np.nanmax(bg):.1f}] mg/dL")
    print(f"    CV:    {cv:.1f}%")
    print(f"    TIR:   {tir:.1f}%  (70–180 mg/dL)")
    print(f"    TBR:   {tbr:.1f}%  (<70 mg/dL)")
    print(f"    TAR:   {tar:.1f}%  (>180 mg/dL)")
    if n_nan > 0:
        print(f"    NaN:   {n_nan} samples ({n_nan / len(bg) * 100:.1f}% — sensor dropout)")


# ═══════════════════════════════════════════════════════════════════════
# Pipeline
# ═══════════════════════════════════════════════════════════════════════

async def run_pipeline() -> int:
    from agents.post_processor.config.loader import load_dotenv
    load_dotenv()

    from agents.simulator.agent.loop import SimulatorAgent
    from agents.post_processor.agent.loop import PostProcessorAgent
    from agents.post_processor.config.schema import Config

    # ── Load unified config ───────────────────────────────────────────
    config_path = PROJECT_ROOT / "config.yaml"
    root_config = Config.from_yaml(config_path) if config_path.exists() else Config()

    sim_output_dir = str(OUTPUT_DIR / "cgm_raw")
    proc_output_path = str(OUTPUT_DIR / "cgm_processed" / "cgm_24h_processed.json")

    # ==================================================================
    # Step 1: Simulator Agent — generate 24h CGM data
    # ==================================================================
    print("=" * 70)
    print("Step 1: SimulatorAgent — generating 24h CGM data via MGIPSim")
    print("=" * 70)

    sim_config = root_config.for_agent("simulator")
    sim_agent = SimulatorAgent(sim_config)
    # config.yaml caps max_tool_iterations at 5, which is too few for the
    # 8-step workflow (load_history -> read_schema -> [research] -> narrative
    # -> params -> reflect -> run -> save_record). Bump for this demo only.
    sim_agent.max_iterations = max(sim_agent.max_iterations, 20)

    user_query = (
        "Please simulate a realistic 24-hour CGM trace for Patient A from the Shanghai "
        "T1DM dataset (subject 1007). Before choosing parameters, inspect "
        "`/Users/a1234567/Sensor/SensorSim/engines/mgipsim/PARAMETERS.json` and pick the "
        "combination that best reproduces this patient's physiology and daily routine.\n\n"
        "Patient A is an adult with Type 1 diabetes, body weight roughly 60-80 kg and "
        "normal renal function. She manages her glucose with multiple daily subcutaneous "
        "injections (MDI, no pump): fast-acting Novolin R ~5 IU before each main meal and "
        "insulin glargine 6 IU as her basal dose around 21:00. There is no automated "
        "closed-loop control and no SGLT2 inhibitor therapy.\n\n"
        "Her typical day looks like this:\n"
        "- Breakfast around 07:45-09:00: a small, carb-light meal such as 200 ml milk with "
        "coffee, a small apple (~40 g) and an oat cake (~35 g) — roughly 20-30 g of carbs.\n"
        "- Lunch around 11:15-13:00: a modest plate of rice (~80 g), meat (~100 g) and "
        "vegetables — roughly 20-30 g of carbs.\n"
        "- An afternoon snack around 15:00, usually a piece of fruit like a plum (~150 g) "
        "— roughly 10-20 g of carbs.\n"
        "- Dinner around 17:45-21:00: coarse grains (~50 g), fish (~100 g), vegetables "
        "(~50 g) and a small meat patty — roughly 10-20 g of carbs.\n"
        "- No structured exercise (no running or cycling) during the day.\n\n"
        "The total daily carbohydrate intake is on the low side (~60-100 g), meals are "
        "eaten at a normal pace (about 30-60 minutes), and the snack is brief (5-15 "
        "minutes). Please retrieve the MGIPSim parameter schema, then choose values "
        "(model, controller, meal timings/carbs, insulin multipliers, body weight, renal "
        "function, activity, drug settings, etc.) that together reproduce this patient's "
        "routine as closely as possible so the simulated CGM looks realistic."
    )

    try:
        sim_result = await sim_agent.simulate(
            modality="cgm",
            user_query=user_query,
            session_key="demo:cgm:real-simulation",
            output_dir=sim_output_dir,
            output_format="json",
        )
    finally:
        await sim_agent.close()

    if not sim_result.output_path:
        print("\nERROR: Simulator did not produce output.")
        return 1

    print(f"\n  Output:     {sim_result.output_path}")
    print(f"  Engine:     {sim_result.engine_name}")
    print(f"  Reflection: {'PASSED' if sim_result.reflection_passed else 'FAILED'}")
    print(f"  Tools used: {', '.join(set(sim_result.tools_used))}")
    print(f"\n  Narrative (first 300 chars):\n  {sim_result.narrative[:300]}...")

    # ==================================================================
    # Step 2: Post-Processor Agent — enhance realism
    # ==================================================================
    print("\n" + "=" * 70)
    print("Step 2: PostProcessorAgent — enhancing realism")
    print("=" * 70)

    pp_config = root_config.for_agent("post_processor")
    pp_agent = PostProcessorAgent(pp_config)
    pp_agent.max_iterations = max(pp_agent.max_iterations, 20)

    try:
        proc_result = await pp_agent.process(
            simulation_path=sim_result.output_path,
            narrative=sim_result.narrative,
            parameters=sim_result.params_used,
            session_key="demo:cgm:real-postprocess",
            output_path=proc_output_path,
        )
    finally:
        await pp_agent.close()

    actual_proc_path = proc_result.output_path or proc_output_path
    print(f"\n  Output:        {actual_proc_path}")
    print(f"  Modifications: {len(proc_result.modifications)}")
    print(f"  Tools used:    {', '.join(set(proc_result.tools_used))}")

    # ==================================================================
    # Step 3: Load data and visualise
    # ==================================================================
    print("\n" + "=" * 70)
    print("Step 3: Visualisation")
    print("=" * 70)

    # Load raw simulator output
    time_raw, bg_raw = load_cgm(sim_result.output_path)

    # Load processed output (may be JSON or NPZ depending on what agent chose).
    # Fallback chain:
    #   1. The path the Reporter wrote (only present if validator verdict ≠ FAIL).
    #   2. Anything else under outputs/cgm_processed/ from this or a prior run.
    #   3. The workspace signals.npz for THIS run — always present, contains the
    #      actual modifier output even when Reporter was blocked by FAIL verdict.
    #   4. Last-ditch: copy the raw and emit a loud warning.
    proc_source = "Reporter output"
    if Path(actual_proc_path).exists():
        time_proc, bg_proc = load_cgm(actual_proc_path)
    else:
        proc_dir = OUTPUT_DIR / "cgm_processed"
        candidates = (
            list(proc_dir.glob("*.json")) + list(proc_dir.glob("*.npz"))
            if proc_dir.exists() else []
        )
        if candidates:
            actual_proc_path = str(candidates[0])
            proc_source = f"prior cgm_processed/ artifact ({Path(actual_proc_path).name})"
            time_proc, bg_proc = load_cgm(actual_proc_path)
        elif getattr(proc_result, "run_id", None):
            ws_path = (
                PROJECT_ROOT
                / "agents/post_processor/workspace/runs"
                / proc_result.run_id
                / "signals.npz"
            )
            if ws_path.exists():
                proc_source = (
                    f"workspace signals.npz (Reporter did not run — verdict "
                    f"likely FAIL; this is the actual modifier output)"
                )
                time_proc, bg_proc = load_cgm_from_npz(ws_path)
            else:
                print("  WARNING: No processed output AND no workspace signals — plotting raw.")
                proc_source = "RAW (no processed signal available)"
                time_proc, bg_proc = time_raw.copy(), bg_raw.copy()
        else:
            print("  WARNING: No processed output found and no run_id — plotting raw.")
            proc_source = "RAW (no processed signal available)"
            time_proc, bg_proc = time_raw.copy(), bg_raw.copy()
    print(f"  Processed source: {proc_source}")

    # Convert to hours
    time_h_raw = time_to_hours(time_raw)
    time_h_proc = time_to_hours(time_proc)

    # Clinical stats
    print_stats("Raw (simulator)", bg_raw)
    print_stats("Processed (post-processor)", bg_proc)

    # Plot individual traces
    plot_single(
        time_h_raw, bg_raw,
        title="Simulator output — 24h CGM trace (raw engine)",
        save_path=OUTPUT_DIR / "cgm_raw_trace.png",
        color="#1f77b4",
    )
    plot_single(
        time_h_proc, bg_proc,
        title="Post-processor output — 24h CGM trace (realism-enhanced)",
        save_path=OUTPUT_DIR / "cgm_processed_trace.png",
        color="#ff7f0e",
    )

    # Plot comparison
    plot_comparison(
        time_h_raw, bg_raw,
        time_h_proc, bg_proc,
        save_path=OUTPUT_DIR / "cgm_comparison.png",
    )

    print(f"\n{'=' * 70}")
    print(f"Demo complete. All outputs saved to: {OUTPUT_DIR}/")
    print(f"{'=' * 70}")
    return 0


# ═══════════════════════════════════════════════════════════════════════
# Entry point
# ═══════════════════════════════════════════════════════════════════════

if __name__ == "__main__":
    sys.exit(asyncio.run(run_pipeline()))
