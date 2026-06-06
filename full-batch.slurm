#!/bin/bash
#SBATCH --nodes=1
#SBATCH --ntasks-per-node=1
#SBATCH --job-name=sensorsim-cgm-1k
#SBATCH --output=/work/nvme/bfsv/shared_data/SensorSim_data/CGM/logs/full-batch_%j.out
#SBATCH --time=48:00:00
#SBATCH --mem=64G
#SBATCH --cpus-per-task=32
#SBATCH --partition=cpu
#SBATCH --account=besp-delta-cpu

# Run with:  sbatch full-batch.slurm
# Local test:  bash full-batch.slurm
#
# Generates ~1000 simulated CGM signals in 10 independent batches of 200
# candidates each (executed yield ~30-50%, so plan for some shortfall).
# After each simulator batch the most-recent manifest is auto-picked up by
# demo_post_process_manifest.py and the processed signals are written to
# /work/nvme/bfsv/shared_data/SensorSim_data/CGM/post_processor/ with names
# of the form <original_basename>_post_processed.json (no cross-batch
# collisions because mgipsim outputs carry timestamp + 6-char hash).

echo "job is starting on $(hostname) at $(date -Is)"
cd /u/siruili3ucla/SensorSim

uv sync
source .venv/bin/activate
echo "Git commit hash: $(git rev-parse HEAD)"

N_BATCHES=25
# Per-batch simulator candidate count. Default (100) lives in
# demo_batch_simulator.py. Override by either:
#   (a) submitting with env var: `N_CANDIDATES=500 sbatch full-batch.slurm`
#   (b) uncommenting and editing the line below.
# export N_CANDIDATES=200

PP_OUTPUT_DIR="/work/nvme/bfsv/shared_data/SensorSim_data/CGM/post_processor"
PP_CONCURRENCY=8
# NOTE: PP_MAX_ITERS / --max-tool-iterations is a no-op after the state-machine
# migration (no LLM Orchestrator iteration loop). Per-sub-agent iteration caps
# live in config.yaml under agents.post_processor.max_iterations.
# PP_MAX_ITERS=20

mkdir -p "$PP_OUTPUT_DIR"
mkdir -p /work/nvme/bfsv/shared_data/SensorSim_data/CGM/logs

for i in $(seq 1 "$N_BATCHES"); do
    echo ""
    echo "════════════════════════════════════════════════════════════════"
    echo "  Batch $i/$N_BATCHES — simulator + post-processor"
    echo "  start: $(date -Is)"
    echo "════════════════════════════════════════════════════════════════"

    if ! uv run python demo_batch_simulator.py; then
        echo "ERROR: simulator failed on batch $i" >&2
        continue
    fi

    # Pick up the manifest this batch just wrote (newest cgm_run_*.json
    # by mtime). Explicit rather than relying on demo_post_process_manifest's
    # auto-discovery so the pairing is unambiguous even if other jobs are
    # writing to outputs/ concurrently.
    manifest=$(ls -t outputs/cgm_batch/cgm_run_*.json 2>/dev/null | head -n 1)
    if [ -z "$manifest" ]; then
        echo "ERROR: no manifest produced by batch $i" >&2
        continue
    fi
    echo "  manifest: $manifest"

    if ! uv run python demo_post_process_manifest.py "$manifest" \
            --output-dir "$PP_OUTPUT_DIR" \
            --concurrency "$PP_CONCURRENCY"; then
            # --max-tool-iterations "$PP_MAX_ITERS"  # no-op after state-machine migration
        echo "ERROR: post-processor failed on batch $i" >&2
        continue
    fi

    echo "  batch $i done at $(date -Is)"
done

echo ""
echo "All $N_BATCHES batches complete at $(date -Is)"
echo "Simulated raw signals : /work/nvme/bfsv/shared_data/SensorSim_data/CGM/simulator/raw_signal/"
echo "Post-processed signals: $PP_OUTPUT_DIR"
