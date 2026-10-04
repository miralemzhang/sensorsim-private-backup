#!/bin/bash
#SBATCH --account=bijv-delta-gpu
#SBATCH --partition=gpuA100x4
#SBATCH --job-name=emg-angle-pretrain
#SBATCH --nodes=1
#SBATCH --gpus-per-node=1
#SBATCH --cpus-per-task=16
#SBATCH --mem=64g
#SBATCH --time=48:00:00
#SBATCH --output=/work/hdd/bijv/miralemzhang/emg_eval/runs/angle_pretrain/slurm-%j.out

# Full NeuroPose and vemg2pose training. Set DATA_LOCATION to the unpacked
# emg2pose corpus (metadata.csv and every session HDF5). The interpreter must
# provide pytorch-lightning. This file is not submitted by default.
set -euo pipefail
DATA_LOCATION=${DATA_LOCATION:?set DATA_LOCATION to the full emg2pose directory}
PYTHON=${PYTHON:?set PYTHON to an interpreter that provides pytorch-lightning}
export PYTHONUNBUFFERED=1
mkdir -p /work/hdd/bijv/miralemzhang/emg_eval/runs/angle_pretrain
"$PYTHON" /work/nvme/bijv/miralemzhang/emg_eval/pretrain/angle/train_angle.py \
  --data-location "$DATA_LOCATION" \
  --split full_split \
  --epochs 500 \
  --train
