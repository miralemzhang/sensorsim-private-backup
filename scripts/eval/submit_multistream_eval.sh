#!/bin/bash
# Usage: submit_multistream_eval.sh METHOD CKPT FACTORY DATASET_CONFIG [JOB_TAG]
set -euo pipefail

if [[ $# -lt 4 || $# -gt 5 ]]; then
  echo "Usage: $0 METHOD CKPT FACTORY DATASET_CONFIG [JOB_TAG]" >&2
  exit 2
fi

METHOD="$1"
CKPT_PATH="$2"
DATASET_FACTORY="$3"
DATASET_CONFIG="$4"
JOB_TAG="${5:-$(date +%Y%m%d_%H%M)}"

case "$METHOD" in
  simclr|dino|ar_transformer|ar_gru|patchtst|relcon) ;;
  *) echo "ERROR: unsupported method: $METHOD" >&2; exit 2 ;;
esac
[[ -f "$CKPT_PATH" ]] || { echo "ERROR: checkpoint not found: $CKPT_PATH" >&2; exit 2; }
[[ -f "$DATASET_CONFIG" ]] || { echo "ERROR: config not found: $DATASET_CONFIG" >&2; exit 2; }
CKPT_PATH="$(realpath "$CKPT_PATH")"
DATASET_CONFIG="$(realpath "$DATASET_CONFIG")"

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "$SCRIPT_DIR/../.." && pwd)"
# SLURM logs must live on a filesystem with quota headroom. /projects/besp is a
# shared allocation that can exceed its inode quota (breaking --output creation
# and killing jobs at ~6s with no log); default logs to /work/hdd instead and
# allow an explicit override via LOG_DIR.
LOG_DIR="${LOG_DIR:-/work/hdd/bgbj/miralemzhang/multistream_logs}"
mkdir -p "$LOG_DIR"

SB_EXTRA=()
[[ -n "${SLURM_ACCOUNT_OVERRIDE:-}" ]] && SB_EXTRA+=(--account "$SLURM_ACCOUNT_OVERRIDE")
[[ -n "${SLURM_PARTITION_OVERRIDE:-}" ]] && SB_EXTRA+=(--partition "$SLURM_PARTITION_OVERRIDE")
[[ -n "${SLURM_TIME_OVERRIDE:-}" ]] && SB_EXTRA+=(--time "$SLURM_TIME_OVERRIDE")

sbatch \
  ${SB_EXTRA[@]+"${SB_EXTRA[@]}"} \
  --job-name="msft_${METHOD}_${JOB_TAG}" \
  --output="$LOG_DIR/%x_%j.out" \
  --export="ALL,METHOD=$METHOD,CKPT_PATH=$CKPT_PATH,DATASET_FACTORY=$DATASET_FACTORY,DATASET_CONFIG=$DATASET_CONFIG,JOB_TAG=$JOB_TAG,REPO_ROOT=$REPO_ROOT" \
  "$SCRIPT_DIR/eval_multistream_full_finetune.sbatch"
