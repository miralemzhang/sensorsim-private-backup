#!/bin/bash
#SBATCH --job-name=hml_ret_smoke
#SBATCH --output=/work/hdd/bgbj/miralemzhang/multistream-scratch/hml_retrieval_out/logs/pretrain_smoke_%j.out
#SBATCH --account=bhhn-dtai-gh
#SBATCH --time=01:00:00
#SBATCH --partition=ghx4
#SBATCH --gres=gpu:2
#SBATCH --nodes=1
#SBATCH --ntasks=1
#SBATCH --cpus-per-task=24
#SBATCH --mem=128G
set -euo pipefail

module load python/miniforge3_pytorch/2.12.0

ROOT=/work/hdd/bgbj/miralemzhang/multistream-scratch
OUT=$ROOT/hml_retrieval_out/smoke_seed1234
export PYTHONPATH="$ROOT:$HOME/.local/lib/python3.12/site-packages:${PYTHONPATH:-}"
export OMP_NUM_THREADS=4
cd "$ROOT"

python -m unittest hml_retrieval.tests.test_core -v

for backbone in attend tinyhar deepconvlstm cnn1d transformer; do
  for modality in acc accgyro; do
    run_out="$OUT/${backbone}_${modality}"
    echo "SMOKE_START backbone=$backbone modality=$modality"
    torchrun --standalone --nproc_per_node=2 -m hml_retrieval.train \
      --config hml_retrieval/configs/base.yaml \
      --output-dir "$run_out" \
      --backbone "$backbone" \
      --modality "$modality" \
      --max-epochs 3 \
      --max-steps-per-epoch 2 \
      --limit-train 128 \
      --limit-val 32
    test -s "$run_out/best_val_loss.pt"
    test -s "$run_out/last.pt"
    echo "SMOKE_DONE backbone=$backbone modality=$modality"
  done
done

# Exercise DDP optimizer/model/temperature/RNG restoration for one configuration.
torchrun --standalone --nproc_per_node=2 -m hml_retrieval.train \
  --config hml_retrieval/configs/base.yaml \
  --output-dir "$OUT/cnn1d_acc" \
  --resume "$OUT/cnn1d_acc/last.pt" \
  --backbone cnn1d \
  --modality acc \
  --max-epochs 4 \
  --max-steps-per-epoch 1 \
  --limit-train 128 \
  --limit-val 32

echo "PRETRAIN_SMOKE_COMPLETE"
