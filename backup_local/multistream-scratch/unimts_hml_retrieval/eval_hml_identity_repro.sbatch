#!/bin/bash
#SBATCH --job-name=unimts-hml-repro
#SBATCH --account=bhzt-dtai-gh
#SBATCH --partition=ghx4
#SBATCH --nodes=1
#SBATCH --gpus-per-node=1
#SBATCH --ntasks-per-node=1
#SBATCH --cpus-per-task=16
#SBATCH --mem=64G
#SBATCH --time=02:00:00
#SBATCH --output=/work/hdd/bgbj/miralemzhang/multistream-scratch/unimts_hml_retrieval/logs/%x_%j.out
#SBATCH --error=/work/hdd/bgbj/miralemzhang/multistream-scratch/unimts_hml_retrieval/logs/%x_%j.err

# Published UniMTS.pth + official-pipeline repro (epoch_10..100, best_loss) + our HML 22lk.
set -euo pipefail
ROOT=/work/hdd/bgbj/miralemzhang/multistream-scratch/unimts_hml_retrieval
mkdir -p "$ROOT/logs" "$ROOT/out"

module load python/miniforge3_pytorch/2.12.0
export PYTHONPATH="/u/miralemzhang/.local/lib/python3.12/site-packages:${PYTHONPATH:-}"
export OMP_NUM_THREADS=8

python -c "import torch,clip; print('torch',torch.__version__,'GPU',torch.cuda.get_device_name(0),'clip OK')"
python "$ROOT/eval_hml_identity_retrieval.py" \
    --split test \
    --which best_map \
    --output "$ROOT/out/hml_identity_test_retrieval_repro.json"
