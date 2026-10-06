#!/bin/bash
#SBATCH --job-name=hml-ret-joint
#SBATCH --account=bijv-dtai-gh
#SBATCH --partition=ghx4-interactive
#SBATCH --nodes=1
#SBATCH --gpus-per-node=1
#SBATCH --ntasks-per-node=1
#SBATCH --cpus-per-task=16
#SBATCH --mem=64G
#SBATCH --time=00:30:00
#SBATCH --output=/work/hdd/bgbj/miralemzhang/multistream-scratch/unimts_hml_retrieval/logs/%x_%j.out
#SBATCH --error=/work/hdd/bgbj/miralemzhang/multistream-scratch/unimts_hml_retrieval/logs/%x_%j.err

# HML identity-test retrieval: official_repro + joint_random/6x (skip old hml_exp*).
set -euo pipefail
ROOT=/work/hdd/bgbj/miralemzhang/multistream-scratch/unimts_hml_retrieval
mkdir -p "$ROOT/logs" "$ROOT/out"

module load python/miniforge3_pytorch/2.12.0
export PYTHONPATH="/u/miralemzhang/.local/lib/python3.12/site-packages:${PYTHONPATH:-}"
export OMP_NUM_THREADS=8

python -c "import torch,clip; print('torch',torch.__version__,'GPU',torch.cuda.get_device_name(0),'clip OK')"
python "$ROOT/eval_hml_identity_retrieval.py" \
    --split test \
    --skip-ours \
    --output "$ROOT/out/hml_identity_test_retrieval_joint_r20.json"
echo "=== Done (exit $?) ==="
