#!/bin/bash
#SBATCH --account=bijv-delta-gpu
#SBATCH --partition=gpuA100x4
#SBATCH --job-name=emg-gesture-pretrain
#SBATCH --nodes=1
#SBATCH --gpus-per-node=1
#SBATCH --cpus-per-task=16
#SBATCH --mem=64g
#SBATCH --time=48:00:00
#SBATCH --output=/work/hdd/bijv/miralemzhang/emg_eval/runs/gesture_pretrain/slurm-%j.out

# Leave-one-subject-out training for the full FlexWear-HD and Hyser PR sets.
# This file is not submitted by default.
set -euo pipefail
PYTHON=${PYTHON:-/work/nvme/bijv/miralemzhang/emg_eval/envs/opensim-x86/bin/python}
export PYTHONUNBUFFERED=1
mkdir -p /work/hdd/bijv/miralemzhang/emg_eval/runs/gesture_pretrain
"$PYTHON" /work/nvme/bijv/miralemzhang/emg_eval/pretrain/gesture/train_gesture.py \
  --dataset both \
  --epochs 25 \
  --all-folds \
  --require-full \
  --train
