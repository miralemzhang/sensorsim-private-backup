#!/bin/bash
# GPU re-score of saved paper checkpoints with stair / downstairs logits removed.
#SBATCH --job-name=mask_reeval
#SBATCH --account=bijv-dtai-gh
#SBATCH --partition=ghx4-interactive
#SBATCH --time=00:40:00
#SBATCH --gres=gpu:1
#SBATCH --nodes=1
#SBATCH --ntasks=1
#SBATCH --cpus-per-task=4
#SBATCH --mem=32G
#SBATCH --output=/work/nvme/besp/miralemzhang/ptft_paper_out/logs/%x_%j.out
set -euo pipefail
unset PTFT_BACKBONE_LR || true
unset PTFT_MASK_CLASSES || true
cd /projects/besp/miralemzhang/SensorSim-multistream
if command -v module >/dev/null 2>&1; then
  module load python/miniforge3_pytorch/2.12.0
fi
export PYTHONPATH="/projects/besp/miralemzhang/SensorSim-multistream:/work/hdd/bgbj/miralemzhang/multistream-scratch:${PYTHONPATH:-}"
python /work/nvme/besp/miralemzhang/ptft_paper_out/reeval_mask_logits.py
