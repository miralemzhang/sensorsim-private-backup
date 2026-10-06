#!/bin/bash
# Full training script prepared for post-smoke approval. Do not submit implicitly.
#SBATCH --job-name=hml_ret_full
#SBATCH --output=/work/hdd/bgbj/miralemzhang/multistream-scratch/hml_retrieval_out/logs/full_%A_%a.out
#SBATCH --account=bhhn-dtai-gh
#SBATCH --time=1-00:00:00
#SBATCH --partition=ghx4
#SBATCH --gres=gpu:2
#SBATCH --nodes=1
#SBATCH --ntasks=1
#SBATCH --cpus-per-task=24
#SBATCH --mem=128G
#SBATCH --array=0-9
set -euo pipefail

module load python/miniforge3_pytorch/2.12.0

ROOT=/work/hdd/bgbj/miralemzhang/multistream-scratch
OUT_ROOT=$ROOT/hml_retrieval_out/full
export PYTHONPATH="$ROOT:$HOME/.local/lib/python3.12/site-packages:${PYTHONPATH:-}"
export OMP_NUM_THREADS=4
cd "$ROOT"

backbones=(attend attend tinyhar tinyhar deepconvlstm deepconvlstm cnn1d cnn1d transformer transformer)
modalities=(acc accgyro acc accgyro acc accgyro acc accgyro acc accgyro)
backbone=${backbones[$SLURM_ARRAY_TASK_ID]}
modality=${modalities[$SLURM_ARRAY_TASK_ID]}
out="$OUT_ROOT/${backbone}_${modality}_seed1234"

if [[ -e "$out/last.pt" ]]; then
  echo "Refusing to overwrite existing full run: $out" >&2
  exit 2
fi

torchrun --standalone --nproc_per_node=2 -m hml_retrieval.train \
  --config hml_retrieval/configs/base.yaml \
  --output-dir "$out" \
  --backbone "$backbone" \
  --modality "$modality"

CUDA_VISIBLE_DEVICES=0 python -m hml_retrieval.evaluate \
  --checkpoint "$out/best_val_loss.pt" \
  --backbone "$backbone" \
  --modality "$modality" \
  --split test \
  --output "$out/test.json"

echo "FULL_RUN_COMPLETE backbone=$backbone modality=$modality"
