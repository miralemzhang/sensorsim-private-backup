#!/bin/bash
# Interactive slot: Shoaib cnn GroupNorm then ResNet.
# ghx4-interactive allows one running job and two submissions, wall <= 2h.
#SBATCH --job-name=sh_cnn_rn
#SBATCH --account=bijv-dtai-gh
#SBATCH --partition=ghx4-interactive
#SBATCH --time=02:00:00
#SBATCH --gres=gpu:1
#SBATCH --nodes=1
#SBATCH --ntasks=1
#SBATCH --cpus-per-task=8
#SBATCH --mem=64G
#SBATCH --output=/work/nvme/besp/miralemzhang/ptft_paper_out/logs/%x_%j.out
set -euo pipefail
bash /work/nvme/besp/miralemzhang/ptft_paper_out/run_senaug_try.sbatch cnn
bash /work/nvme/besp/miralemzhang/ptft_paper_out/run_senaug_try.sbatch resnet
