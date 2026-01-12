#!/bin/bash
#SBATCH --job-name=nhanes_melp_pretrain
#SBATCH --output=/u/sarahhjiang/ondemand/data/sys/dashboard/batch_connect/motion_benchmark/logs/melp_pretrain_%j.out
#SBATCH --error=/u/sarahhjiang/ondemand/data/sys/dashboard/batch_connect/motion_benchmark/logs/melp_pretrain_%j.err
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

# Run inside this workspace (writable). Slurm sets $SLURM_SUBMIT_DIR to where you ran sbatch from.
cd "${SLURM_SUBMIT_DIR:-/u/sarahhjiang/ondemand/data/sys/dashboard/batch_connect/motion_benchmark}"
mkdir -p logs

# Ensure Python finds MELP
export PYTHONPATH="$(pwd):${PYTHONPATH:-}"
echo "PYTHONPATH set to: $PYTHONPATH"

echo "Starting pretraining..."
export PYTORCH_CUDA_ALLOC_CONF=expandable_segments:True

python -m ts_ssl.run \
    --config ts_ssl/config/default.yaml \
    --config ts_ssl/config/methods/melp.yaml \
    --config ts_ssl/config/presets/small.yaml

echo "Training job completed successfully at $(date)."