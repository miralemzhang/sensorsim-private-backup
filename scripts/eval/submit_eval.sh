#!/bin/bash
# Convenience submitter for the eval_motion.sbatch script.
#
# Usage:
#   scripts/eval/submit_eval.sh METHOD MODE CKPT_PATH [JOB_TAG] [extra=VAR ...]
#
# Examples:
#   scripts/eval/submit_eval.sh simclr full_finetune \
#       /work/hdd/bgbj/motion_checkpoints/simclr/last.ckpt v2
#
#   scripts/eval/submit_eval.sh ar_transformer full_finetune \
#       /work/hdd/bgbj/motion_checkpoints/ar_transformer/last.ckpt v2 \
#       FT_ES_WARMUP=50 FT_ES_MIN_EPOCHS=80
#
# Any KEY=VALUE arg after JOB_TAG is forwarded into --export so the sbatch
# script picks it up (e.g. FT_LR=5e-5, BATCH_SIZE=1024).
set -euo pipefail

if [[ $# -lt 3 ]]; then
  echo "usage: $0 METHOD MODE CKPT_PATH [JOB_TAG] [KEY=VALUE ...]" >&2
  exit 1
fi

METHOD="$1"; shift
MODE="$1"; shift
CKPT_PATH="$1"; shift
JOB_TAG="${1:-}"; if [[ $# -gt 0 ]]; then shift; fi

REPO_ROOT="/u/zongzhex/motion_benchmark_downstream"
SBATCH_FILE="$REPO_ROOT/scripts/eval/eval_motion.sbatch"
mkdir -p "$REPO_ROOT/logs"

case "$MODE" in
  linear_probe) PREFIX="lp" ;;
  full_finetune) PREFIX="ff" ;;
  *) echo "MODE must be linear_probe or full_finetune" >&2; exit 2 ;;
esac

JOB_NAME="${PREFIX}_${METHOD}"
[[ -n "$JOB_TAG" ]] && JOB_NAME="${JOB_NAME}_${JOB_TAG}"

# Build --export string. SLURM splits --export on commas, so KV values that
# themselves contain commas (e.g. DATASETS=[a,b,c]) MUST NOT be passed via
# --export. Instead we export them in the parent shell, which then propagates
# through --export=ALL.
EXPORTS="ALL,METHOD=$METHOD,MODE=$MODE,CKPT_PATH=$CKPT_PATH"
for kv in "$@"; do
  if [[ "$kv" == *","* ]]; then
    key="${kv%%=*}"
    val="${kv#*=}"
    echo "  exporting $key in parent shell (value contains commas, can't use --export)"
    export "$key"="$val"
  else
    EXPORTS="$EXPORTS,$kv"
  fi
done

echo "Submitting: $JOB_NAME"
echo "  method: $METHOD"
echo "  mode:   $MODE"
echo "  ckpt:   $CKPT_PATH"
echo "  extra:  $*"
sbatch \
  --job-name="$JOB_NAME" \
  --export="$EXPORTS" \
  "$SBATCH_FILE"
