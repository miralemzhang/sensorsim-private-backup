#!/bin/bash
# Submit one from-scratch multi-stream finetune job.
# Usage: submit_scratch_eval.sh MODEL DATASET_CONFIG JOB_TAG [EXTRA_DOTLIST...]
#   MODEL           tinyhar|attend|deepconvlstm|cnn1d|transformer
#   DATASET_CONFIG  path to repo dataset yaml (e.g. .../config/datasets/opp_g.yaml)
#   JOB_TAG         short tag for output dir / job name
#   EXTRA_DOTLIST   e.g. multistream.dataset.mode=real_plus_sim multistream.dataset.sim_ratio=2.0
set -euo pipefail

MODEL="$1"; DATASET_CONFIG="$2"; JOB_TAG="$3"; shift 3
EXTRA_ARGS="$*"

case "$MODEL" in
  tinyhar|attend|deepconvlstm|cnn1d|transformer) ;;
  *) echo "ERROR: unsupported scratch model: $MODEL" >&2; exit 2 ;;
esac
[[ -f "$DATASET_CONFIG" ]] || { echo "ERROR: config not found: $DATASET_CONFIG" >&2; exit 2; }
DATASET_CONFIG="$(realpath "$DATASET_CONFIG")"

PKG_DIR="/work/hdd/bgbj/miralemzhang/multistream-scratch"
OUT_ROOT="${OUT_ROOT:-/work/hdd/bgbj/miralemzhang/multistream_scratch_out}"
LOG_DIR="${LOG_DIR:-/work/hdd/bgbj/miralemzhang/multistream_logs}"
mkdir -p "$OUT_ROOT" "$LOG_DIR"
OUT_DIR="$OUT_ROOT/scratch_${MODEL}__${JOB_TAG}"

SB_EXTRA=()
[[ -n "${SLURM_ACCOUNT_OVERRIDE:-}" ]] && SB_EXTRA+=(--account "$SLURM_ACCOUNT_OVERRIDE")
[[ -n "${SLURM_PARTITION_OVERRIDE:-}" ]] && SB_EXTRA+=(--partition "$SLURM_PARTITION_OVERRIDE")
[[ -n "${SLURM_TIME_OVERRIDE:-}" ]] && SB_EXTRA+=(--time "$SLURM_TIME_OVERRIDE")

sbatch \
  ${SB_EXTRA[@]+"${SB_EXTRA[@]}"} \
  --job-name="scr_${MODEL}_${JOB_TAG}" \
  --output="$LOG_DIR/%x_%j.out" \
  --export="ALL,SCRATCH_MODEL=$MODEL,DATASET_CONFIG=$DATASET_CONFIG,OUT_DIR=$OUT_DIR,EXTRA_ARGS=$EXTRA_ARGS" \
  "$PKG_DIR/run_scratch_finetune.sbatch"
