#!/bin/bash
#SBATCH --job-name=hml_identity
#SBATCH --output=/work/hdd/bgbj/miralemzhang/multistream-scratch/hml_retrieval_out/logs/identity_%j.out
#SBATCH --account=bhhn-dtai-gh
#SBATCH --time=01:00:00
#SBATCH --partition=ghx4
#SBATCH --gres=gpu:1
#SBATCH --nodes=1
#SBATCH --ntasks=1
#SBATCH --cpus-per-task=4
#SBATCH --mem=64G
set -euo pipefail

module load python/miniforge3_pytorch/2.12.0

ROOT=/work/hdd/bgbj/miralemzhang/multistream-scratch
OUT=/work/nvme/besp/miralemzhang/hml3d_identity
export PYTHONPATH="$HOME/.local/lib/python3.12/site-packages:${PYTHONPATH:-}"
cd "$ROOT"

python hml_retrieval/render_identity.py --split val --out "$OUT"
python hml_retrieval/render_identity.py --split val --out "$OUT" --finalize
python hml_retrieval/render_identity.py --split test --out "$OUT"
python hml_retrieval/render_identity.py --split test --out "$OUT" --finalize

echo "IDENTITY_RENDER_COMPLETE"
