#!/bin/bash
#SBATCH --nodes=1
#SBATCH --ntasks-per-node=1
#SBATCH --job-name=sensorsim-utu
#SBATCH --output=/work/nvme/bfwz/shared_data/SensorSim_utu/logs/full-batch-utu_%j.out
#SBATCH --time=48:00:00
#SBATCH --mem=64G
#SBATCH --cpus-per-task=32
#SBATCH --partition=cpu
#SBATCH --account=bijv-delta-cpu

# ============================================================================
# full-batch-utu.slurm
#
# Batch-generate simulated 30 s ECG + PPG (utu_biosignal engine) with the
# batch-sampler simulator pipeline. Simulator only — no post-processing
# (agents/post_processor/fixed_pipeline ships only the mgipsim/cgm recipe).
#
# Job layout (Tier-1 speed-up):
#   1. `prime` ONCE per job: primer web research + memory consolidation
#      (MEMORY.md -> MEMORY.compiled.md). No batch pays for it again.
#   2. N_WORKERS parallel worker loops, each running `generate --skip-primer`
#      for its share of N_BATCHES. Workers share raw_signal/ and
#      params_history/ (file names are globally unique; the history index
#      tolerates concurrent loaders). Per-worker LLM concurrency is
#      TOTAL_*_CONCURRENCY / N_WORKERS so the job-wide rate stays bounded.
#
# Run with:    sbatch full-batch-utu.slurm
# Local test:  bash full-batch-utu.slurm
#
# Account / partition: the #SBATCH defaults above can be overridden at submit
# time (command-line options take precedence over #SBATCH lines), e.g.
#   sbatch --account=bfwz-delta-cpu full-batch-utu.slurm
#   N_BATCHES=2 N_CANDIDATES=10 sbatch --account=bfsv-delta-cpu full-batch-utu.slurm
#   N_WORKERS=4 TOTAL_FINALIZE_CONCURRENCY=16 sbatch full-batch-utu.slurm
#
# The log directory in --output must exist BEFORE submitting (Slurm opens the
# log before this script runs):
#   mkdir -p /work/nvme/bfwz/shared_data/SensorSim_utu/logs
#
# Output (flat layout, every batch writes into the same directory):
#   $SIM_RAW_ROOT/utu_biosignal_<ts>_<uuid>.npz   8 channels + time (+ simulation_config)
#   $SIM_RAW_ROOT/utu_biosignal_<ts>_<uuid>.json  metadata (narrative if enabled,
#       noise/artifact labels, RR sequence, ECG->PPG offsets), parameters,
#       statistics; array fields hold the .npz file name (--format npz_json)
# params_history: $SIM_CONFIG (default config_utu.yaml) sets shared_output_root
# to $DATA_ROOT, so records go to $DATA_ROOT/UTU_biosignal/simulator/params_history/
# (+ its _index.json). Run blackboards go to agents/simulator/workspace/runs/<run_id>/.
# Per-worker stdout goes to $DATA_ROOT/logs/full-batch-utu_<job>_w<k>.log.
#
# Duration: fixed at 30 s / 200 Hz by engines/utu_biosignal/PARAMETERS.json
# (duration_s range [30, 30]) — it is not a knob of this script.
# ============================================================================

echo "job is starting on $(hostname) at $(date -Is)"
cd /u/siruili3ucla/SensorSim

uv sync
source .venv/bin/activate
echo "Git commit hash: $(git rev-parse HEAD 2>/dev/null || echo n/a)"

# ── Configuration (all env-overridable: `VAR=... sbatch full-batch-utu.slurm`) ──
MODALITY="${MODALITY:-ecg_ppg}"      # simulator modality; ecg_ppg -> utu_biosignal engine
N_BATCHES="${N_BATCHES:-50}"         # number of simulator batches (job-wide)
N_CANDIDATES="${N_CANDIDATES:-100}"  # candidates sampled per simulator batch
N_WORKERS="${N_WORKERS:-1}"          # parallel generate processes
OUT_FORMAT="${OUT_FORMAT:-npz_json}" # simulator output format: json | npz | npz_json
SIM_CONFIG="${SIM_CONFIG:-config_utu.yaml}"  # simulator config (config.yaml + bfwz shared_output_root)
SKIP_PRIME="${SKIP_PRIME:-0}"        # 1 = reuse the existing MEMORY.compiled.md (no prime step)
NARRATOR="${NARRATOR:-0}"            # 1 = enable Stage 7b narration (batched LLM, extra ~10-20 s/batch)
# Job-wide LLM concurrency, split evenly across workers.
TOTAL_FILTER_CONCURRENCY="${TOTAL_FILTER_CONCURRENCY:-16}"
TOTAL_FINALIZE_CONCURRENCY="${TOTAL_FINALIZE_CONCURRENCY:-32}"
TOTAL_EXECUTE_CONCURRENCY="${TOTAL_EXECUTE_CONCURRENCY:-${SLURM_CPUS_PER_TASK:-16}}"
# Optional: set SIM_SEED for reproducible per-batch sampling (else diverse/random).
SIM_SEED="${SIM_SEED:-}"

QUERY="${QUERY:-Generate 30-second simultaneous single-lead ECG and PPG recordings from the \
utu_biosignal engine using parameter combinations that are as diverse as possible, so the \
resulting batch covers a broad spectrum of realistic cardiac rhythms, heart rate variability, \
waveform morphologies, sensor noise and motion artifacts. Avoid clustering around a single \
archetype — the goal is maximum intra-batch diversity while keeping every candidate \
physiologically plausible.}"

DATA_ROOT="/work/nvme/bfwz/shared_data/SensorSim_utu"
SIM_RAW_ROOT="${SIM_RAW_ROOT:-$DATA_ROOT/raw_signal}"   # simulator outputs (flat: all batches together)
LOG_DIR="$DATA_ROOT/logs"
JOB_TAG="${SLURM_JOB_ID:-local_$$}"

mkdir -p "$SIM_RAW_ROOT" "$LOG_DIR"

per_worker() {  # per_worker TOTAL -> max(1, TOTAL / N_WORKERS)
    local v=$(( $1 / N_WORKERS )); [ "$v" -lt 1 ] && v=1; echo "$v"
}
if [ "$N_WORKERS" -gt "$TOTAL_FINALIZE_CONCURRENCY" ]; then
    echo "WARNING: N_WORKERS=$N_WORKERS > TOTAL_FINALIZE_CONCURRENCY=$TOTAL_FINALIZE_CONCURRENCY; job-wide LLM concurrency will be $N_WORKERS" >&2
fi
FILTER_CONC=$(per_worker "$TOTAL_FILTER_CONCURRENCY")
FINALIZE_CONC=$(per_worker "$TOTAL_FINALIZE_CONCURRENCY")
EXECUTE_CONC=$(per_worker "$TOTAL_EXECUTE_CONCURRENCY")

echo "config: MODALITY=$MODALITY N_BATCHES=$N_BATCHES N_CANDIDATES=$N_CANDIDATES N_WORKERS=$N_WORKERS"
echo "config: OUT_FORMAT=$OUT_FORMAT SIM_SEED=${SIM_SEED:-<random>} SKIP_PRIME=$SKIP_PRIME NARRATOR=$NARRATOR"
echo "config: per-worker concurrency filter=$FILTER_CONC finalize=$FINALIZE_CONC execute=$EXECUTE_CONC"
echo "config: SIM_RAW_ROOT=$SIM_RAW_ROOT SIM_CONFIG=$SIM_CONFIG"
echo "config: SLURM account=${SLURM_JOB_ACCOUNT:-n/a} partition=${SLURM_JOB_PARTITION:-n/a}"

# ── Step 1: prime ONCE (primer + memory consolidation) ──────────────────────
if [ "$SKIP_PRIME" != "1" ]; then
    echo ""
    echo "════════════════════════════════════════════════════════════════"
    echo "  Prime (once per job)   start: $(date -Is)"
    echo "════════════════════════════════════════════════════════════════"
    t_prime0=$(date +%s)
    if ! uv run python -m agents.simulator prime \
            --modality "$MODALITY" \
            --query "$QUERY" \
            --config "$SIM_CONFIG"; then
        echo "WARNING: prime exited non-zero (consolidation incomplete or failed);" >&2
        echo "         batches read whatever MEMORY.compiled.md exists (raw sections kept for failed groups)" >&2
    fi
    echo "  prime wall-clock: $(( $(date +%s) - t_prime0 )) s"
fi

# ── Step 2: N_WORKERS parallel batch loops ──────────────────────────────────
NARRATOR_ARG=""; [ "$NARRATOR" = "1" ] && NARRATOR_ARG="--narrator"

run_worker() {  # run_worker <k>  (batches k, k+N_WORKERS, ... up to N_BATCHES)
    local k="$1" i n_new
    local wlog="$LOG_DIR/full-batch-utu_${JOB_TAG}_w${k}.log"
    local total=0
    for (( i = k; i <= N_BATCHES; i += N_WORKERS )); do
        echo "[w$k] batch $i/$N_BATCHES start $(date -Is)"
        SIM_SEED_ARG=""
        if [ -n "$SIM_SEED" ]; then
            SIM_SEED_ARG="--seed $((SIM_SEED + i))"
        fi
        local out
        out="$(mktemp)"
        if ! uv run python -m agents.simulator generate \
                --modality "$MODALITY" \
                --n "$N_CANDIDATES" \
                --query "$QUERY" \
                --output-dir "$SIM_RAW_ROOT" \
                --format "$OUT_FORMAT" \
                --config "$SIM_CONFIG" \
                --skip-primer $NARRATOR_ARG \
                --filter-concurrency "$FILTER_CONC" \
                --finalize-concurrency "$FINALIZE_CONC" \
                --execute-concurrency "$EXECUTE_CONC" \
                $SIM_SEED_ARG >"$out" 2>&1; then
            rc=$?
            cat "$out" >>"$wlog"; rm -f "$out"
            if [ "$rc" -eq 3 ]; then
                echo "[w$k] FATAL: batch $i refused (query not primed, exit 3); stopping this worker" >&2
                break
            fi
            echo "[w$k] ERROR: simulator failed on batch $i (rc=$rc, see $wlog)" >&2
            continue
        fi
        cat "$out" >>"$wlog"
        # Count THIS batch's outputs from the simulator's own listing
        # ("  [ 3] /path/file.json") — no directory diffing, so parallel
        # workers never count each other's files.
        n_new=$(grep -cE '^\s+\[\s*[0-9]+\] ' "$out" || true)
        rm -f "$out"
        total=$((total + n_new))
        echo "[w$k] batch $i done $(date -Is): $n_new new signal(s) (worker total $total)"
    done
    echo "$total" >"$LOG_DIR/.count_${JOB_TAG}_w${k}"
}

echo ""
echo "════════════════════════════════════════════════════════════════"
echo "  Batches: $N_BATCHES across $N_WORKERS worker(s)   start: $(date -Is)"
echo "════════════════════════════════════════════════════════════════"
t0=$(date +%s)
for (( k = 1; k <= N_WORKERS; k++ )); do
    run_worker "$k" &
done
wait

n_total=0
for (( k = 1; k <= N_WORKERS; k++ )); do
    f="$LOG_DIR/.count_${JOB_TAG}_w${k}"
    [ -f "$f" ] && n_total=$((n_total + $(cat "$f"))) && rm -f "$f"
done

echo ""
echo "All $N_BATCHES batches complete at $(date -Is)  (wall $(( $(date +%s) - t0 )) s)"
echo "New signals this job: $n_total"
echo "Simulated signals    : $SIM_RAW_ROOT/"
echo "Per-worker logs      : $LOG_DIR/full-batch-utu_${JOB_TAG}_w*.log"
