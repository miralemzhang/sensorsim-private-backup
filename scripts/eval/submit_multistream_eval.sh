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
mkdir -p "$REPO_ROOT/logs"

sbatch \
  --job-name="msft_${METHOD}_${JOB_TAG}" \
  --output="$REPO_ROOT/logs/%x_%j.out" \
  --export="ALL,METHOD=$METHOD,CKPT_PATH=$CKPT_PATH,DATASET_FACTORY=$DATASET_FACTORY,DATASET_CONFIG=$DATASET_CONFIG,JOB_TAG=$JOB_TAG" \
  "$SCRIPT_DIR/eval_multistream_full_finetune.sbatch"
