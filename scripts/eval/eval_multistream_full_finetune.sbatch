#!/bin/bash
#SBATCH --job-name=multistream_ft
#SBATCH --output=%x_%j.out
#SBATCH --time=24:00:00
#SBATCH --partition=ghx4-interactive
#SBATCH --account=bfsv-dtai-gh
#SBATCH --gres=gpu:1
#SBATCH --nodes=1
#SBATCH --ntasks=1
#SBATCH --cpus-per-task=8
#SBATCH --mem=128G

set -euo pipefail

: "${METHOD:?METHOD is required}"
: "${CKPT_PATH:?CKPT_PATH is required}"
: "${DATASET_FACTORY:?DATASET_FACTORY (module.path:function) is required}"
: "${DATASET_CONFIG:?DATASET_CONFIG YAML path is required}"

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "$SCRIPT_DIR/../.." && pwd)"
PRESET="${PRESET:-small}"
PYTHON_BIN="${PYTHON_BIN:-python}"
JOB_TAG="${JOB_TAG:-manual}"
OUT_ROOT="${OUT_ROOT:-$REPO_ROOT/outputs/multistream}"
EXTRA_ARGS="${EXTRA_ARGS:-}"

if [[ ! -f "$CKPT_PATH" ]]; then
  echo "ERROR: checkpoint not found: $CKPT_PATH" >&2
  exit 1
fi
if [[ ! -f "$DATASET_CONFIG" ]]; then
  echo "ERROR: dataset config not found: $DATASET_CONFIG" >&2
  exit 1
fi

if command -v module >/dev/null 2>&1; then
  module purge
  module load "${CUDA_MODULE:-cuda/12.2.0}"
fi

cd "$REPO_ROOT"
export PYTHONPATH="$REPO_ROOT:${PYTHONPATH:-}"
OUTPUT_DIR="$OUT_ROOT/${METHOD}__${JOB_TAG}__${SLURM_JOB_ID:-local}"

echo "method:   $METHOD"
echo "ckpt:     $CKPT_PATH"
echo "factory:  $DATASET_FACTORY"
echo "config:   $DATASET_CONFIG"
echo "output:   $OUTPUT_DIR"

# shellcheck disable=SC2086
"$PYTHON_BIN" -m ts_ssl.scripts.run_multistream_full_finetune \
  --config "$REPO_ROOT/ts_ssl/config/methods/${METHOD}.yaml" \
  --config "$REPO_ROOT/ts_ssl/config/presets/${PRESET}.yaml" \
  --config "$REPO_ROOT/ts_ssl/config/multistream_full_finetune.yaml" \
  --config "$DATASET_CONFIG" \
  --checkpoint "$CKPT_PATH" \
  --dataset-factory "$DATASET_FACTORY" \
  --output-dir "$OUTPUT_DIR" \
  method.name="$METHOD" \
  $EXTRA_ARGS
