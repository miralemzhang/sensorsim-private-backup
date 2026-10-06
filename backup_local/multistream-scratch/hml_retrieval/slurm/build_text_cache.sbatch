#!/bin/bash
#SBATCH --job-name=hml_clip_text
#SBATCH --output=/work/hdd/bgbj/miralemzhang/multistream-scratch/hml_retrieval_out/logs/text_cache_%j.out
#SBATCH --account=bhhn-dtai-gh
#SBATCH --time=00:30:00
#SBATCH --partition=ghx4
#SBATCH --gres=gpu:1
#SBATCH --nodes=1
#SBATCH --ntasks=1
#SBATCH --cpus-per-task=8
#SBATCH --mem=64G
set -euo pipefail

module load python/miniforge3_pytorch/2.12.0

ROOT=/work/hdd/bgbj/miralemzhang/multistream-scratch
OUT=/work/nvme/besp/miralemzhang/hml3d_clip_vitb32_text
export PYTHONPATH="$HOME/.local/lib/python3.12/site-packages:${PYTHONPATH:-}"
cd "$ROOT"

python -m hml_retrieval.text_cache --out "$OUT" --batch-size 512 --device cuda
echo "TEXT_CACHE_COMPLETE"
