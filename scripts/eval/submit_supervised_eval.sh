#!/bin/bash
# Convenience submitter for supervised motion baselines.
#
# Usage:
#   scripts/eval/submit_supervised_eval.sh MODEL [JOB_TAG] [KEY=VALUE ...]
#
# Examples:
#   scripts/eval/submit_supervised_eval.sh cnn fp32
#   scripts/eval/submit_supervised_eval.sh vit fp32 DATASETS='[harth,Recofit]'
#   scripts/eval/submit_supervised_eval.sh cnn cnn5m \
#       eval_motion.supervised.model.cnn_base_channels=144
set -euo pipefail

if [[ $# -lt 1 ]]; then
  echo "usage: $0 MODEL(cnn|vit) [JOB_TAG] [KEY=VALUE ...]" >&2
  exit 1
fi

MODEL="$1"; shift
JOB_TAG="${1:-}"; if [[ $# -gt 0 ]]; then shift; fi

REPO_ROOT="/u/zongzhex/motion_benchmark_downstream"
SBATCH_FILE="$REPO_ROOT/scripts/eval/eval_motion_supervised.sbatch"
mkdir -p "$REPO_ROOT/logs"

case "$MODEL" in
  cnn|vit) ;;
  *) echo "MODEL must be cnn or vit" >&2; exit 2 ;;
esac

JOB_NAME="sup_${MODEL}"
[[ -n "$JOB_TAG" ]] && JOB_NAME="${JOB_NAME}_${JOB_TAG}"

EXPORTS="ALL,MODEL=$MODEL"
HYDRA_ARGS=()
for kv in "$@"; do
  key="${kv%%=*}"
  val="${kv#*=}"

  # Uppercase shell-style names are env vars consumed by the sbatch script.
  # Dotlist keys (e.g. eval_motion.supervised.model.cnn_base_channels=144)
  # must be forwarded through EXTRA_ARGS so Hydra sees them.
  if [[ ! "$key" =~ ^[A-Za-z_][A-Za-z0-9_]*$ ]]; then
    HYDRA_ARGS+=("$kv")
  elif [[ "$kv" == *","* ]]; then
    key="${kv%%=*}"
    val="${kv#*=}"
    echo "  exporting $key in parent shell (value contains commas, can't use --export)"
    export "$key"="$val"
  else
    EXPORTS="$EXPORTS,$kv"
  fi
done

if (( ${#HYDRA_ARGS[@]} )); then
  EXTRA_ARGS="${HYDRA_ARGS[*]}"
  echo "  exporting EXTRA_ARGS in parent shell: $EXTRA_ARGS"
  export EXTRA_ARGS
fi

echo "Submitting: $JOB_NAME"
echo "  model: $MODEL"
echo "  extra: $*"
sbatch \
  --job-name="$JOB_NAME" \
  --export="$EXPORTS" \
  "$SBATCH_FILE"
