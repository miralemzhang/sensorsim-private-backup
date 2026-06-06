#!/bin/bash
#SBATCH --nodes=1
#SBATCH --ntasks-per-node=1
#SBATCH --job-name=sensorsim-fixpost
#SBATCH --output=/work/nvme/bfsv/shared_data/SensorSim_data/CGM/logs/full-batch-fixpost_%j.out
#SBATCH --time=48:00:00
#SBATCH --mem=64G
#SBATCH --cpus-per-task=32
#SBATCH --partition=cpu
#SBATCH --account=besp-delta-cpu

# ============================================================================
# full-batch-fixpost.slurm
#
# Batch-generate simulated CGM data with the current simulator pipeline, then
# post-process each generated trace with the DETERMINISTIC fixed_pipeline
# (agents/post_processor/fixed_pipeline) — no LLM in the post-processing loop.
#
# Run with:    sbatch full-batch-fixpost.slurm
# Local test:  bash full-batch-fixpost.slurm
#
# Per batch:
#   1. python -m agents.simulator generate  -> raw signals into a per-batch dir
#   2. fixed_pipeline (master seed 42)       -> post-processed signals
#
# POST-PROCESSING SEED (per requirement): master seed = 42.
#   The fixed_pipeline derives every stochastic step's RNG from
#   (master_seed, step_name, channel_name) — it does NOT key on the file. So
#   running the built-in `fixed_pipeline batch --seed 42` would give EVERY
#   trace the identical dawn magnitude, calibration gain/offset, and AR(2)
#   sensor-noise vector — an undesirable dataset artifact. Instead the driver
#   below keeps master seed 42 but derives a per-FILE seed from it
#   (derive_seed(42, filename)), so the whole run is fully reproducible while
#   each trace gets its own independent sensor realization. Set POST_SEED to
#   change the master.
#
# Engine is selectable (default mgipsim). The simulator engine is chosen by
# MODALITY (cgm -> mgipsim); ENGINE selects the matching fixed_pipeline recipe.
# NOTE: fixed_pipeline currently ships only the mgipsim/cgm recipe.
# ============================================================================

echo "job is starting on $(hostname) at $(date -Is)"
cd /u/siruili3ucla/SensorSim

uv sync
source .venv/bin/activate
echo "Git commit hash: $(git rev-parse HEAD 2>/dev/null || echo n/a)"

# ── Configuration (all env-overridable: `VAR=... sbatch full-batch-fixpost.slurm`) ──
MODALITY="${MODALITY:-cgm}"          # simulator modality; cgm -> mgipsim engine
ENGINE="${ENGINE:-mgipsim}"          # fixed_pipeline recipe (must match MODALITY's engine)
N_BATCHES="${N_BATCHES:-3}"         # number of simulator+post-process batches
N_CANDIDATES="${N_CANDIDATES:-100}"  # candidates sampled per simulator batch (yield ~30-50%)
POST_SEED="${POST_SEED:-42}"         # fixed_pipeline MASTER seed (required: 42)
PP_FORMAT="${PP_FORMAT:-both}"       # fixed_pipeline output format: npz | json | both
# Optional: set SIM_SEED for reproducible per-batch sampling (else diverse/random).
SIM_SEED="${SIM_SEED:-}"

QUERY="${QUERY:-Generate 24 hours CGM (continuous glucose monitor) traces from the mgipsim \
glucose-insulin engine using parameter combinations that are as diverse as possible, so the \
resulting batch covers a broad spectrum of realistic glycemic behavior. Avoid clustering around \
a single archetype — the goal is maximum intra-batch diversity while keeping every candidate \
physiologically plausible.}"

DATA_ROOT="/work/nvme/bfsv/shared_data/SensorSim_data/CGM"
SIM_RAW_ROOT="${SIM_RAW_ROOT:-$DATA_ROOT/fixpost/raw_signal}"     # simulator raw signals (per-batch subdirs)
POST_ROOT="${POST_ROOT:-$DATA_ROOT/fixpost/post_processed}"      # fixed_pipeline outputs (per-batch subdirs)

mkdir -p "$SIM_RAW_ROOT" "$POST_ROOT" "$DATA_ROOT/logs"

echo "config: MODALITY=$MODALITY ENGINE=$ENGINE N_BATCHES=$N_BATCHES N_CANDIDATES=$N_CANDIDATES"
echo "config: POST_SEED(master)=$POST_SEED PP_FORMAT=$PP_FORMAT SIM_SEED=${SIM_SEED:-<random>}"
echo "config: SIM_RAW_ROOT=$SIM_RAW_ROOT"
echo "config: POST_ROOT=$POST_ROOT"

for i in $(seq 1 "$N_BATCHES"); do
    echo ""
    echo "════════════════════════════════════════════════════════════════"
    echo "  Batch $i/$N_BATCHES — simulator + fixed_pipeline post-process"
    echo "  start: $(date -Is)"
    echo "════════════════════════════════════════════════════════════════"

    RAW_DIR="$SIM_RAW_ROOT/batch_$i"
    POST_DIR="$POST_ROOT/batch_$i"
    mkdir -p "$RAW_DIR" "$POST_DIR"

    # Per-batch sampling seed: reproducible if SIM_SEED is set, else random/diverse.
    SIM_SEED_ARG=""
    if [ -n "$SIM_SEED" ]; then
        SIM_SEED_ARG="--seed $((SIM_SEED + i))"
    fi

    # ── Step 1: generate simulated signals into this batch's raw dir ──
    if ! uv run python -m agents.simulator generate \
            --modality "$MODALITY" \
            --n "$N_CANDIDATES" \
            --query "$QUERY" \
            --output-dir "$RAW_DIR" \
            --format json \
            $SIM_SEED_ARG; then
        echo "ERROR: simulator failed on batch $i" >&2
        continue
    fi

    n_raw=$(find "$RAW_DIR" -maxdepth 1 -name '*.json' 2>/dev/null | wc -l)
    echo "  simulator produced $n_raw raw signal file(s) in $RAW_DIR"
    if [ "$n_raw" -eq 0 ]; then
        echo "ERROR: no raw signals produced by batch $i; skipping post-process" >&2
        continue
    fi

    # ── Step 2: deterministic post-process (master seed $POST_SEED, per-file derived) ──
    if ! RAW_DIR="$RAW_DIR" POST_DIR="$POST_DIR" ENGINE="$ENGINE" \
         POST_SEED="$POST_SEED" PP_FORMAT="$PP_FORMAT" \
         uv run python - <<'PYEOF'; then
import os
from pathlib import Path

from agents.post_processor.fixed_pipeline import process_file
from agents.post_processor.fixed_pipeline.core.seeding import derive_seed

raw_dir = Path(os.environ["RAW_DIR"])
post_dir = Path(os.environ["POST_DIR"])
engine = os.environ.get("ENGINE") or None            # None -> auto-detect
master_seed = int(os.environ.get("POST_SEED", "42"))
fmt = os.environ.get("PP_FORMAT", "both")
suffix = ".npz" if fmt in ("npz", "both") else ".json"

files = sorted(f for f in raw_dir.glob("*.json") if f.name not in ("config.json", "config.yaml"))
print(f"  fixed_pipeline: {len(files)} file(s); master_seed={master_seed} (per-file derived), engine={engine or 'auto'}")

ok = 0
for n, f in enumerate(files, 1):
    # Per-file master seed derived from the run's master seed + filename:
    # reproducible (same file+master -> same output) yet independent across files
    # (no shared noise/calibration realization).
    file_seed = derive_seed(master_seed, f.stem)
    out_path = post_dir / (f.stem + suffix)
    try:
        res = process_file(
            input_path=str(f),
            output_path=str(out_path),
            engine=engine,
            master_seed=file_seed,
            save_format=fmt,
            include_original=True,
        )
        ok += 1
        if n % 25 == 0 or n == len(files):
            print(f"    [{n}/{len(files)}] {len(res.steps_applied)} steps -> {res.output_path}")
    except Exception as exc:  # noqa: BLE001 - surface per-file errors, keep going
        print(f"    ERROR on {f.name}: {exc}")

print(f"  fixed_pipeline done: {ok}/{len(files)} succeeded -> {post_dir}")
raise SystemExit(0 if ok == len(files) else 1)
PYEOF
        echo "WARNING: post-process had failures on batch $i (see log above)" >&2
    fi

    echo "  batch $i done at $(date -Is)"
done

echo ""
echo "All $N_BATCHES batches complete at $(date -Is)"
echo "Simulated raw signals : $SIM_RAW_ROOT/batch_*/"
echo "Post-processed signals: $POST_ROOT/batch_*/"
