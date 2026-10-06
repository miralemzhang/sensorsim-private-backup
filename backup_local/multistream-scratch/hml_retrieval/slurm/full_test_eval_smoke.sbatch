#!/bin/bash
#SBATCH --job-name=hml_fulleval
#SBATCH --output=/work/hdd/bgbj/miralemzhang/multistream-scratch/hml_retrieval_out/logs/full_test_eval_%j.out
#SBATCH --account=bhhn-dtai-gh
#SBATCH --time=00:20:00
#SBATCH --partition=ghx4
#SBATCH --gres=gpu:1
#SBATCH --nodes=1
#SBATCH --ntasks=1
#SBATCH --cpus-per-task=12
#SBATCH --mem=64G
set -euo pipefail

module load python/miniforge3_pytorch/2.12.0
ROOT=/work/hdd/bgbj/miralemzhang/multistream-scratch
RUN=$ROOT/hml_retrieval_out/full_val_smoke_seed1234
export PYTHONPATH="$ROOT:$HOME/.local/lib/python3.12/site-packages:${PYTHONPATH:-}"
cd "$ROOT"

python -m hml_retrieval.evaluate \
  --checkpoint "$RUN/best_val_loss.pt" \
  --backbone cnn1d \
  --modality acc \
  --split test \
  --output "$RUN/test_full_smoke.json"

test -s "$RUN/test_full_smoke.json"
test -s "$RUN/test_full_smoke.csv"
echo "FULL_TEST_EVAL_SMOKE_COMPLETE"
