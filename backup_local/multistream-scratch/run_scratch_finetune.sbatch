#!/bin/bash
#SBATCH --job-name=scratch_ft
#SBATCH --time=00:30:00
#SBATCH --partition=ghx4
#SBATCH --gres=gpu:1
#SBATCH --nodes=1
#SBATCH --ntasks=1
#SBATCH --cpus-per-task=8
#SBATCH --mem=128G
set -uo pipefail

: "${SCRATCH_MODEL:?SCRATCH_MODEL is required (tinyhar|attend|deepconvlstm|cnn1d|transformer)}"
: "${DATASET_CONFIG:?DATASET_CONFIG YAML path is required}"
: "${OUT_DIR:?OUT_DIR is required}"

REPO_ROOT="${REPO_ROOT:-/projects/besp/miralemzhang/SensorSim-multistream}"
SCRATCH_PKG_DIR="${SCRATCH_PKG_DIR:-/work/hdd/bgbj/miralemzhang/multistream-scratch}"
SCRATCH_CONFIG="${SCRATCH_CONFIG:-$SCRATCH_PKG_DIR/configs/scratch/${SCRATCH_MODEL}.yaml}"
DATASET_FACTORY="${DATASET_FACTORY:-ts_ssl.eval.multistream_datasets:build_multistream_loaders}"
EXTRA_ARGS="${EXTRA_ARGS:-}"

if command -v module >/dev/null 2>&1; then
  module load "${ENV_MODULE:-python/miniforge3_pytorch/2.12.0}"
fi
cd "$REPO_ROOT"
# ts_ssl (repo) + ts_ssl_scratch (out-of-repo package) + user-site (einops).
export PYTHONPATH="$REPO_ROOT:$SCRATCH_PKG_DIR:$HOME/.local/lib/python3.12/site-packages:${PYTHONPATH:-}"

echo "model:    scratch/$SCRATCH_MODEL"
echo "config:   $SCRATCH_CONFIG"
echo "dataset:  $DATASET_CONFIG"
echo "output:   $OUT_DIR"
echo "extra:    $EXTRA_ARGS"

# shellcheck disable=SC2086
python -m ts_ssl.scripts.run_multistream_full_finetune \
  --config "$REPO_ROOT/ts_ssl/config/multistream_full_finetune.yaml" \
  --config "$DATASET_CONFIG" \
  --config "$SCRATCH_CONFIG" \
  --dataset-factory "$DATASET_FACTORY" \
  --output-dir "$OUT_DIR" \
  $EXTRA_ARGS
