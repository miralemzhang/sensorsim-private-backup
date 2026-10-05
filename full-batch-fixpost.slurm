#!/bin/bash
#SBATCH --nodes=1
#SBATCH --ntasks-per-node=1
#SBATCH --job-name=sensorsim-fixpost
#SBATCH --output=/work/nvme/bfsv/shared_data/SensorSim_data/CGM/logs/full-batch-fixpost_%j.out
#SBATCH --time=48:00:00
#SBATCH --mem=64G
#SBATCH --cpus-per-task=32
#SBATCH --partition=cpu
#SBATCH --account=bfsw-delta-cpu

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
# Job layout (Tier-1 speed-up):
#   1. `prime` ONCE per job: primer web research + memory consolidation
#      (MEMORY.md -> MEMORY.compiled.md).
#   2. N_WORKERS parallel worker loops; per worker, per batch:
#        a. python -m agents.simulator generate --skip-primer -> raw signals
#        b. fixed_pipeline (master seed $POST_SEED)     -> post-processed signals
#      A worker post-processes exactly the files its own generate call listed
#      (parsed from the simulator's stdout), so parallel workers sharing the
#      flat raw dir never touch each other's files.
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
N_BATCHES="${N_BATCHES:-50}"         # number of simulator+post-process batches (job-wide)
N_CANDIDATES="${N_CANDIDATES:-100}"  # candidates sampled per simulator batch (yield ~30-50%)
N_WORKERS="${N_WORKERS:-1}"          # parallel generate processes
POST_SEED="${POST_SEED:-42}"         # fixed_pipeline MASTER seed (required: 42)
PP_FORMAT="${PP_FORMAT:-both}"       # fixed_pipeline output format: npz | json | both
SIM_CONFIG="${SIM_CONFIG:-config.yaml}"
SKIP_PRIME="${SKIP_PRIME:-0}"        # 1 = reuse the existing MEMORY.compiled.md (no prime step)
NARRATOR="${NARRATOR:-0}"            # 1 = enable Stage 7b narration (batched LLM)
TOTAL_FILTER_CONCURRENCY="${TOTAL_FILTER_CONCURRENCY:-16}"
TOTAL_FINALIZE_CONCURRENCY="${TOTAL_FINALIZE_CONCURRENCY:-32}"
TOTAL_EXECUTE_CONCURRENCY="${TOTAL_EXECUTE_CONCURRENCY:-${SLURM_CPUS_PER_TASK:-16}}"
# Optional: set SIM_SEED for reproducible per-batch sampling (else diverse/random).
SIM_SEED="${SIM_SEED:-}"

QUERY="${QUERY:-Generate 24 hours CGM (continuous glucose monitor) traces from the mgipsim \
glucose-insulin engine using parameter combinations that are as diverse as possible, so the \
resulting batch covers a broad spectrum of realistic glycemic behavior. Avoid clustering around \
a single archetype — the goal is maximum intra-batch diversity while keeping every candidate \
physiologically plausible.}"

DATA_ROOT="/work/nvme/bfsv/shared_data/SensorSim_data/CGM"
SIM_RAW_ROOT="${SIM_RAW_ROOT:-$DATA_ROOT/fixpost/raw_signal}"     # simulator raw signals (flat: all batches together)
POST_ROOT="${POST_ROOT:-$DATA_ROOT/fixpost/post_processed}"      # fixed_pipeline outputs (flat: all batches together)
LOG_DIR="$DATA_ROOT/logs"
JOB_TAG="${SLURM_JOB_ID:-local_$$}"

mkdir -p "$SIM_RAW_ROOT" "$POST_ROOT" "$LOG_DIR"

per_worker() {  # per_worker TOTAL -> max(1, TOTAL / N_WORKERS)
    local v=$(( $1 / N_WORKERS )); [ "$v" -lt 1 ] && v=1; echo "$v"
}
if [ "$N_WORKERS" -gt "$TOTAL_FINALIZE_CONCURRENCY" ]; then
    echo "WARNING: N_WORKERS=$N_WORKERS > TOTAL_FINALIZE_CONCURRENCY=$TOTAL_FINALIZE_CONCURRENCY; job-wide LLM concurrency will be $N_WORKERS" >&2
fi
FILTER_CONC=$(per_worker "$TOTAL_FILTER_CONCURRENCY")
FINALIZE_CONC=$(per_worker "$TOTAL_FINALIZE_CONCURRENCY")
EXECUTE_CONC=$(per_worker "$TOTAL_EXECUTE_CONCURRENCY")

echo "config: MODALITY=$MODALITY ENGINE=$ENGINE N_BATCHES=$N_BATCHES N_CANDIDATES=$N_CANDIDATES N_WORKERS=$N_WORKERS"
echo "config: POST_SEED(master)=$POST_SEED PP_FORMAT=$PP_FORMAT SIM_SEED=${SIM_SEED:-<random>} SKIP_PRIME=$SKIP_PRIME NARRATOR=$NARRATOR"
echo "config: per-worker concurrency filter=$FILTER_CONC finalize=$FINALIZE_CONC execute=$EXECUTE_CONC"
echo "config: SIM_RAW_ROOT=$SIM_RAW_ROOT"
echo "config: POST_ROOT=$POST_ROOT"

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

# ── Step 2: N_WORKERS parallel batch loops (generate + post-process) ────────
NARRATOR_ARG=""; [ "$NARRATOR" = "1" ] && NARRATOR_ARG="--narrator"

post_process() {  # post_process <file-list>  (paths, one per line)
    RAW_LIST="$1" POST_DIR="$POST_ROOT" ENGINE="$ENGINE" \
    POST_SEED="$POST_SEED" PP_FORMAT="$PP_FORMAT" \
    uv run python - <<'PYEOF'
import os
from pathlib import Path

from agents.post_processor.fixed_pipeline import process_file
from agents.post_processor.fixed_pipeline.core.seeding import derive_seed

post_dir = Path(os.environ["POST_DIR"])
engine = os.environ.get("ENGINE") or None            # None -> auto-detect
master_seed = int(os.environ.get("POST_SEED", "42"))
fmt = os.environ.get("PP_FORMAT", "both")
suffix = ".npz" if fmt in ("npz", "both") else ".json"

# Exactly the files THIS batch's simulator call reported (one path per line).
with open(os.environ["RAW_LIST"]) as fh:
    files = sorted(Path(l.strip()) for l in fh if l.strip())
files = [f for f in files if f.suffix == ".json" and f.exists()]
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
}

run_worker() {  # run_worker <k>  (batches k, k+N_WORKERS, ... up to N_BATCHES)
    local k="$1" i n_raw
    local wlog="$LOG_DIR/full-batch-fixpost_${JOB_TAG}_w${k}.log"
    local total=0
    for (( i = k; i <= N_BATCHES; i += N_WORKERS )); do
        echo "[w$k] batch $i/$N_BATCHES start $(date -Is)"
        SIM_SEED_ARG=""
        if [ -n "$SIM_SEED" ]; then
            SIM_SEED_ARG="--seed $((SIM_SEED + i))"
        fi
        local out list
        out="$(mktemp)"; list="$(mktemp)"
        # ── Step a: generate simulated signals ──
        if ! uv run python -m agents.simulator generate \
                --modality "$MODALITY" \
                --n "$N_CANDIDATES" \
                --query "$QUERY" \
                --output-dir "$SIM_RAW_ROOT" \
                --format json \
                --config "$SIM_CONFIG" \
                --skip-primer $NARRATOR_ARG \
                --filter-concurrency "$FILTER_CONC" \
                --finalize-concurrency "$FINALIZE_CONC" \
                --execute-concurrency "$EXECUTE_CONC" \
                $SIM_SEED_ARG >"$out" 2>&1; then
            rc=$?
            cat "$out" >>"$wlog"; rm -f "$out" "$list"
            if [ "$rc" -eq 3 ]; then
                echo "[w$k] FATAL: batch $i refused (query not primed, exit 3); stopping this worker" >&2
                break
            fi
            echo "[w$k] ERROR: simulator failed on batch $i (rc=$rc, see $wlog)" >&2
            continue
        fi
        cat "$out" >>"$wlog"
        # This batch's raw files, from the simulator's own listing ("  [ 3] /path").
        sed -nE 's/^\s+\[\s*[0-9]+\] (.+)$/\1/p' "$out" >"$list"
        rm -f "$out"
        n_raw=$(wc -l <"$list")
        echo "[w$k] batch $i: simulator produced $n_raw new raw signal file(s)"
        if [ "$n_raw" -eq 0 ]; then
            echo "[w$k] ERROR: no raw signals produced by batch $i; skipping post-process" >&2
            rm -f "$list"
            continue
        fi
        # ── Step b: deterministic post-process of exactly those files ──
        if ! post_process "$list" >>"$wlog" 2>&1; then
            echo "[w$k] WARNING: post-process had failures on batch $i (see $wlog)" >&2
        fi
        rm -f "$list"
        total=$((total + n_raw))
        echo "[w$k] batch $i done $(date -Is) (worker total $total)"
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
echo "Raw signals this job  : $n_total"
echo "Simulated raw signals : $SIM_RAW_ROOT/"
echo "Post-processed signals: $POST_ROOT/"
echo "Per-worker logs       : $LOG_DIR/full-batch-fixpost_${JOB_TAG}_w*.log"
