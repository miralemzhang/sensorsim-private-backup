#!/bin/bash
#SBATCH --job-name=nhanes_patchtst_pretrain
#SBATCH --output=/u/sarahhjiang/logs/patchtst_pretrain_%j.out
#SBATCH --error=/u/sarahhjiang/logs/patchtst_pretrain_%j.err
#SBATCH --time=4:00:00
#SBATCH --partition=gpuA40x4
#SBATCH --account=besp-delta-gpu
#SBATCH --gres=gpu:1
#SBATCH --nodes=1
#SBATCH --ntasks-per-node=1
#SBATCH --cpus-per-task=16
#SBATCH --mem=128G

set -euo pipefail
trap 'echo "Job terminated at $(date)"; exit 1' ERR SIGINT SIGTERM

echo "========== NHANES Pretraining =========="
date

# ----------------------------------------------------
# Activate environment
# ----------------------------------------------------
eval "$(conda shell.bash hook)"
conda activate melp_env
cd /u/aanand2/motion_benchmark/MELP_accel

# Ensure Python finds MELP
export PYTHONPATH="$(pwd):${PYTHONPATH:-}"
echo "PYTHONPATH set to: $PYTHONPATH"

echo "Starting pretraining..."
export PYTORCH_CUDA_ALLOC_CONF=expandable_segments:True

python -m ts_ssl.run \
    --config ts_ssl/config/default.yaml \
    --config ts_ssl/config/methods/simclr.yaml \
    --config ts_ssl/config/presets/small.yaml

echo "Training job completed successfully at $(date)."