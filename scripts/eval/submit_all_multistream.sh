#!/bin/bash
# Usage: submit_all_multistream.sh FACTORY DATASET_CONFIG [JOB_TAG]
set -euo pipefail

if [[ $# -lt 2 || $# -gt 3 ]]; then
  echo "Usage: $0 module.path:function DATASET_CONFIG [JOB_TAG]" >&2
  exit 2
fi

DATASET_FACTORY="$1"
DATASET_CONFIG="$2"
JOB_TAG="${3:-$(date +%Y%m%d_%H%M)}"
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
SUBMIT="$SCRIPT_DIR/submit_multistream_eval.sh"

declare -A CKPTS=(
  [simclr]="/work/hdd/bgbj/motion_checkpoints/simclr/last.ckpt"
  [dino]="/work/hdd/bgbj/motion_checkpoints/dino/last.ckpt"
  [ar_transformer]="/work/hdd/bgbj/motion_checkpoints/ar_transformer/last.ckpt"
  [ar_gru]="/work/hdd/bgbj/motion_checkpoints/ar_gru/last.ckpt"
  [patchtst]="/work/hdd/bgbj/motion_checkpoints/patchtst/last.ckpt"
  [relcon]="/work/hdd/bgbj/motion_checkpoints/relcon/last.ckpt"
)

for METHOD in simclr dino ar_transformer ar_gru patchtst relcon; do
  CKPT_PATH="${CKPTS[$METHOD]}"
  if [[ ! -f "$CKPT_PATH" ]]; then
    echo "skip $METHOD (missing checkpoint: $CKPT_PATH)"
    continue
  fi
  "$SUBMIT" "$METHOD" "$CKPT_PATH" "$DATASET_FACTORY" "$DATASET_CONFIG" "$JOB_TAG"
done
