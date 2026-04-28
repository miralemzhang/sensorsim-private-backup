#!/bin/bash
# Submit LP + FF for the standard set of methods using their canonical
# checkpoints. Edit the CKPTS map below if you want to re-target.
#
# Optional first arg = JOB_TAG (default: today's date stamp).
set -euo pipefail

JOB_TAG="${1:-$(date +%Y%m%d_%H%M)}"
REPO_ROOT="/u/zongzhex/motion_benchmark_downstream"
SUBMIT="$REPO_ROOT/scripts/eval/submit_eval.sh"

declare -A CKPTS=(
  [simclr]="/work/hdd/bgbj/motion_checkpoints/simclr/last.ckpt"
  [dino]="/work/hdd/bgbj/motion_checkpoints/dino/last.ckpt"
  [ar_transformer]="/work/hdd/bgbj/motion_checkpoints/ar_transformer/last.ckpt"
  [ar_gru]="/work/hdd/bgbj/motion_checkpoints/ar_gru/last.ckpt"
  [patchtst]="/work/hdd/bgbj/motion_checkpoints/patchtst/last.ckpt"
  [relcon]="/work/hdd/bgbj/motion_checkpoints/relcon/last.ckpt"
)

for METHOD in simclr dino ar_transformer ar_gru patchtst relcon; do
  CKPT="${CKPTS[$METHOD]:-}"
  if [[ -z "$CKPT" || ! -f "$CKPT" ]]; then
    echo "skip $METHOD (missing ckpt: $CKPT)"
    continue
  fi
  "$SUBMIT" "$METHOD" linear_probe   "$CKPT" "$JOB_TAG"
  "$SUBMIT" "$METHOD" full_finetune  "$CKPT" "$JOB_TAG"
done
