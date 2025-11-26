#!/bin/bash
#SBATCH --job-name=melp_1min_512
#SBATCH --output=/u/sarahhjiang/logs/melp_1min_512_%j.out
#SBATCH --error=/u/sarahhjiang/logs/melp_1min_512_%j.err
#SBATCH --time=24:00:00
#SBATCH --partition=gpuA100x4
#SBATCH --account=besp-delta-gpu
#SBATCH --gres=gpu:4
#SBATCH --nodes=1
#SBATCH --ntasks-per-node=4
#SBATCH --cpus-per-task=8
#SBATCH --mem=128G

set -euo pipefail
trap 'echo "Job terminated at $(date)"; exit 1' ERR SIGINT SIGTERM

echo "========== MELP Accelerometer Pretrain (1-hour windows) =========="
date

# ----------------------------------------------------
# Activate environment
# ----------------------------------------------------
source /u/sarahhjiang/miniforge/etc/profile.d/conda.sh
conda activate melp_env
cd /u/sarahhjiang/motion_benchmark/MELP_accel

# Ensure Python finds MELP
export PYTHONPATH="$(pwd):${PYTHONPATH:-}"
echo "PYTHONPATH set to: $PYTHONPATH"

# ----------------------------------------------------
# Path setup (both halves of NHANES dataset)
# ----------------------------------------------------
MANIFEST_PATH="/u/sarahhjiang/motion_benchmark/MELP_accel/splits/accel_manifest.csv"
DATA_ROOT_1="/scratch/besp/shared_data/NHANES/patient_data_final"
DATA_ROOT_2="/scratch/besp/shared_data/NHANES_v2/patient_data_final"
DATA_ROOT="${DATA_ROOT_1},${DATA_ROOT_2}"  # Comma-separated for dataloader
RUN_ID=$(date +%Y%m%d_%H%M%S)
OUTPUT_DIR="/u/sarahhjiang/pretraining/logs/melp_1min_bs512_${RUN_ID}"

echo "Manifest:      ${MANIFEST_PATH}"
echo "Data root 1:   ${DATA_ROOT_1}"
echo "Data root 2:   ${DATA_ROOT_2}"
echo "Output dir:    ${OUTPUT_DIR}"

# Verify files exist
ls -l "${MANIFEST_PATH}" || { echo "Manifest file not found!"; exit 1; }
ls -ld "${DATA_ROOT_1}" || { echo "Data root 1 directory not found!"; exit 1; }
ls -ld "${DATA_ROOT_2}" || { echo "Data root 2 directory not found!"; exit 1; }
mkdir -p "${OUTPUT_DIR}"

export WANDB_API_KEY="a21de30a53abb37bdf6bb49232845dcc577f2cc0"

# ----------------------------------------------------
# Sanity check environment
# ----------------------------------------------------
python - <<'EOF'
import sys, torch
print("Python executable:", sys.executable)
print("CUDA available:", torch.cuda.is_available())
print("GPU count:", torch.cuda.device_count())
if torch.cuda.is_available():
    print("Device 0:", torch.cuda.get_device_name(0))
try:
    import melp
    print("MELP import OK:", melp.__file__)
except Exception as e:
    print("MELP import failed:", e)
EOF

# ----------------------------------------------------
# Training config
# ----------------------------------------------------
# Note: Window size is hardcoded in AccelPretrainDataModule as 1200 samples (1 min at 20Hz)
# Each 10-min file is split into 10 separate 1-min windows

echo "Starting MELP pretraining (1-min windows from 10-min files)..."
export PYTORCH_CUDA_ALLOC_CONF=expandable_segments:True

srun python -u -m scripts.accel.pretrain \
    --data-root "${DATA_ROOT}" \
    --manifest "${MANIFEST_PATH}" \
    --output-dir "${OUTPUT_DIR}" \
    --seed 42 \
    --max-epochs 50 \
    --devices 4 \
    --batch-size 1024 \
    --num-workers 12 \
    --lr 2e-4 \
    --model-size tiny \
    --precision 32 \
    --ssl-channel-mask-prob 0.3 \
    --ssl-timestamp-mask-prob 0.5 --ssl-timestamp-mask-ratio 0.15 \
    --conv-feature-layers "[(256, 10, 5), (256, 3, 2), (128, 3, 2)]" 

echo "Training job completed successfully at $(date)."