#!/bin/bash
#SBATCH --account=bijv-dtai-gh
#SBATCH --partition=ghx4-interactive
#SBATCH --job-name=joint-har
#SBATCH --nodes=1
#SBATCH --ntasks=1
#SBATCH --gpus-per-node=1
#SBATCH --cpus-per-task=8
#SBATCH --mem=48G
#SBATCH --time=02:00:00
#SBATCH --output=/work/nvme/besp/miralemzhang/joint_code/logs/joint_har_%j.out
#SBATCH --error=/work/nvme/besp/miralemzhang/joint_code/logs/joint_har_%j.err

# 22lk Graph + official data.load() + UNI2OURS.
# Compare joint_random_0901 / joint_6x_0901 vs official_repro/best_loss (MACRO 0.398).
set -euo pipefail
cd /work/nvme/besp/miralemzhang/joint_code
module load python/miniforge3_pytorch/2.12.0
export PYTHONPATH="/u/miralemzhang/.local/lib/python3.12/site-packages:${PYTHONPATH:-}"

DATASETS="Opp_g UCIHAR MotionSense w-HAR Shoaib har70plus realworld TNDA-HAR PAMAP USCHAD Mhealth Harth ut-complex Wharf WISDM DSADS UTD-MHAD MMAct"

python -c "import torch,clip,os,evaluate_via_official_22lk as e; print('GPU', torch.cuda.get_device_name(0)); print('eval', os.path.realpath(e.__file__))"

python evaluate_via_official_22lk.py \
  --datasets $DATASETS \
  --ckpt_root checkpoint \
  --tags joint_random_0901 joint_6x_0901 \
  --which best_map best_auroc best_r1 best_r10 best_loss last \
  --gyro 0 --padding_size 200

echo "=== Done (exit $?) ==="
