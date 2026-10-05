#!/bin/bash
#SBATCH --job-name=imu-ppda-batch
#SBATCH --account=bfsv-dtai-gh
#SBATCH --partition=ghx4
#SBATCH --nodes=1
#SBATCH --ntasks-per-node=1
#SBATCH --cpus-per-task=16
#SBATCH --mem=64G
#SBATCH --time=01:00:00
#SBATCH --output=/projects/besp/miralemzhang/SensorSim/logs/imu-batch_%j.out
#SBATCH --error=/projects/besp/miralemzhang/SensorSim/logs/imu-batch_%j.err

# ============================================================================
# full-batch-imu.slurm  —  IMU (PPDA-D + WIMUSim) adaptation of
# full-batch-fixpost.slurm.
#
# Differences vs the CGM fixpost slurm:
#   * Motion source is PPDA's real fitted Dynamics (D), not a registered engine
#     clip; the "generate" step is our own Stage-8 (gen_from_params.py).
#   * B/P/H/E come from the SAME batch-sampler agent (Stages 1-7), driven by
#     ppda/run_agent.py (LLM: prime + bank_synth + filter + finalize).
#   * There is NO fixed_pipeline post-process for IMU (fixed_pipeline ships only
#     the mgipsim/cgm recipe), so the post-process step is dropped.
#   * Env is miniforge + PYTHONPATH (no uv/.venv on this cluster); the agent
#     workspace + outputs go to node-local /tmp (the /projects mount throws
#     intermittent Errno 5 on writes during long runs).
#
# What it measures (the advisor's questions):
#   1. YIELD    — of N_CANDIDATES sampled param sets, how many survive
#                 prune -> filter -> finalize (finalized / N).
#   2. RUNTIME  — per-stage LLM wall-clock + generation wall-clock for the
#                 whole pipeline.
#
# NOTE: LLM stages need OUTBOUND INTERNET (Anthropic API). If ghx4 compute nodes
# are network-isolated, run the two python steps below on an interactive/login
# node instead (they are otherwise identical).
#
# Run:    sbatch full-batch-imu.slurm
# Local:  bash full-batch-imu.slurm
# ============================================================================

echo "job is starting on $(hostname) at $(date -Is)"

module load python/miniforge3_pytorch/2.12.0

REPO=/projects/besp/miralemzhang/SensorSim
cd "$REPO"
export PYTHONPATH="$REPO:/u/miralemzhang/.local/lib/python3.12/site-packages:${PYTHONPATH}"
mkdir -p "$REPO/logs"

echo "Git commit hash: $(git rev-parse HEAD 2>/dev/null || echo n/a)"

# ── Configuration (env-overridable) ──
export N_CANDIDATES="${N_CANDIDATES:-100}"   # sampled param sets (yield denominator)
export BANK_POOL_SIZE="${BANK_POOL_SIZE:-30}" # per-param bank_synth pool (avoid dedup starving yield at large N)
export PPDA_AGENT_WS="${PPDA_AGENT_WS:-/tmp/ppda_agent_ws}"   # node-local agent workspace
export PPDA_OUT_DIR="${PPDA_OUT_DIR:-/tmp/ppda_agent_runs}"   # node-local param output
export GEN_OUT_DIR="${GEN_OUT_DIR:-/tmp/ppda_gen}"            # node-local generated npz
# Datasets: the agent now runs ONCE PER DATASET, injecting that dataset's fixed
# representative clip (activity/native-rate/duration) into the validator+narrator
# context so the review matches the real generated motion. Keep both in sync.
export PPDA_DATASETS="${PPDA_DATASETS:-realdisp,realworld,mmfit}"  # agent runs (Stages 1-7)
export GEN_DATASETS="${GEN_DATASETS:-${PPDA_DATASETS}}"            # generation (Stage 8)
export PPDA_PARAMS_DIR="${PPDA_PARAMS_DIR:-$PPDA_OUT_DIR}"         # where gen reads latest_<ds>.json

echo "config: N_CANDIDATES=$N_CANDIDATES BANK_POOL_SIZE=$BANK_POOL_SIZE"
echo "config: PPDA_DATASETS=$PPDA_DATASETS  GEN_DATASETS=$GEN_DATASETS"

# ── Step 1: LLM Stages 1-7 -> N finalized param sets (+ yield + per-stage timing) ──
echo ""
echo "════════════════════════════════════════════════════════════════"
echo "  Step 1/2 — batch-sampler agent (Stages 1-7)   start: $(date -Is)"
echo "════════════════════════════════════════════════════════════════"
t0=$(date +%s)
if ! python -m ppda.run_agent; then
    echo "ERROR: agent (Stages 1-7) failed" >&2
    exit 1
fi
t1=$(date +%s)
echo "  Step 1 wall-clock: $((t1 - t0)) s"

# ── Step 2: Stage-8 execute -> generate IMU from PPDA-D on surviving params ──
echo ""
echo "════════════════════════════════════════════════════════════════"
echo "  Step 2/2 — generate IMU (PPDA-D)              start: $(date -Is)"
echo "════════════════════════════════════════════════════════════════"
t2=$(date +%s)
if ! python -m ppda.gen_from_params; then
    echo "WARNING: generation had failures (see log above)" >&2
fi
t3=$(date +%s)
echo "  Step 2 wall-clock: $((t3 - t2)) s"

echo ""
echo "════════════════════════════════════════════════════════════════"
echo "  DONE at $(date -Is)"
echo "  /tmp is scratch only; both scripts auto-persist to the project tree:"
echo "  agent params : engines/wimusim/ppda/agent_runs/latest_<dataset>.json"
echo "                 (+ imu_agent_params_<dataset>_<ts>.json, blackboard_<dataset>_<run>.json)"
echo "  generated    : engines/wimusim/ppda/generated/<dataset>/*.npz"
echo "                 (+ gen_summary.json)"
echo "  total wall   : $((t3 - t0)) s"
echo "════════════════════════════════════════════════════════════════"
