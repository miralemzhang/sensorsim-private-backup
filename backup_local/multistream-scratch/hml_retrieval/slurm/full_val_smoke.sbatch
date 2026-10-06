#!/bin/bash
#SBATCH --job-name=hml_fullval
#SBATCH --output=/work/hdd/bgbj/miralemzhang/multistream-scratch/hml_retrieval_out/logs/full_val_smoke_%j.out
#SBATCH --account=bhhn-dtai-gh
#SBATCH --time=00:20:00
#SBATCH --partition=ghx4
#SBATCH --gres=gpu:2
#SBATCH --nodes=1
#SBATCH --ntasks=1
#SBATCH --cpus-per-task=24
#SBATCH --mem=64G
set -euo pipefail

module load python/miniforge3_pytorch/2.12.0
ROOT=/work/hdd/bgbj/miralemzhang/multistream-scratch
OUT=$ROOT/hml_retrieval_out/full_val_smoke_seed1234_${SLURM_JOB_ID}
export PYTHONPATH="$ROOT:$HOME/.local/lib/python3.12/site-packages:${PYTHONPATH:-}"
export OMP_NUM_THREADS=4
cd "$ROOT"

torchrun --standalone --nproc_per_node=2 -m hml_retrieval.train \
  --config hml_retrieval/configs/base.yaml \
  --output-dir "$OUT" \
  --backbone cnn1d \
  --modality acc \
  --max-epochs 1 \
  --max-steps-per-epoch 1 \
  --limit-train 64

echo "FULL_VAL_SMOKE_COMPLETE"
