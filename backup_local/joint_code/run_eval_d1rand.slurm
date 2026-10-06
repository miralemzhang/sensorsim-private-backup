#!/bin/bash
#SBATCH --account=bijv-dtai-gh
#SBATCH --partition=ghx4-interactive
#SBATCH --job-name=d1rand-eval
#SBATCH --nodes=1
#SBATCH --ntasks=1
#SBATCH --gpus-per-node=1
#SBATCH --cpus-per-task=16
#SBATCH --mem=64G
#SBATCH --time=01:00:00
#SBATCH --output=/work/nvme/besp/miralemzhang/joint_code/logs/d1rand_eval_%j.out
#SBATCH --error=/work/nvme/besp/miralemzhang/joint_code/logs/d1rand_eval_%j.err

# HAR 18 zero-shot (22lk + UNI2OURS, gyro=0) then HML identity-test retrieval.
# joint_d1rand_0904: all best_* + last (ep100).
set -euo pipefail
module load python/miniforge3_pytorch/2.12.0
export PYTHONPATH="/u/miralemzhang/.local/lib/python3.12/site-packages:${PYTHONPATH:-}"
export OMP_NUM_THREADS=8

cd /work/nvme/besp/miralemzhang/joint_code
python -c "import torch,clip,os,evaluate_via_official_22lk as e; print('GPU', torch.cuda.get_device_name(0)); print('eval', os.path.realpath(e.__file__))"

DATASETS="Opp_g UCIHAR MotionSense w-HAR Shoaib har70plus realworld TNDA-HAR PAMAP USCHAD Mhealth Harth ut-complex Wharf WISDM DSADS UTD-MHAD MMAct"

echo "========== HAR 18 =========="
python evaluate_via_official_22lk.py \
  --datasets $DATASETS \
  --ckpt_root checkpoint \
  --tags joint_d1rand_0904 \
  --which best_map best_auroc best_r1 best_r10 best_loss last \
  --gyro 0 --padding_size 200

echo "========== HML identity retrieval =========="
ROOT=/work/hdd/bgbj/miralemzhang/multistream-scratch/unimts_hml_retrieval
python "$ROOT/eval_hml_identity_retrieval.py" \
    --split test \
    --skip-ours --skip-official --skip-repro \
    --joint-tags joint_d1rand_0904 \
    --output "$ROOT/out/hml_identity_test_retrieval_d1rand.json"

echo "=== Done (exit $?) ==="
