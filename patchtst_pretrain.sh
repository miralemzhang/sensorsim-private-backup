#!/bin/bash
#SBATCH --job-name=nhanes_patchtst_pretrain
#SBATCH --output=/u/sarahhjiang/logs/patchtst_pretrain_%j.out
#SBATCH --error=/u/sarahhjiang/logs/patchtst_pretrain_%j.err
#SBATCH --time=24:00:00
#SBATCH --partition=gpuA100x4
#SBATCH --account=besp-delta-gpu
#SBATCH --gres=gpu:1
#SBATCH --nodes=1
#SBATCH --ntasks-per-node=1
#SBATCH --cpus-per-task=16
#SBATCH --mem=128G

set -euo pipefail
trap 'echo "Job terminated at $(date)"; exit 1' ERR SIGINT SIGTERM

echo "========== NHANES PatchTST Pretraining (1-min windows from 10-min sequences) =========="
date

# ----------------------------------------------------
# Activate environment
# ----------------------------------------------------
source /u/sarahhjiang/miniforge/etc/profile.d/conda.sh
conda activate melp_env
cd /u/sarahhjiang/motion_benchmark/patchtst_accel

# Ensure Python finds modules
export PYTHONPATH="$(pwd):${PYTHONPATH:-}"
echo "PYTHONPATH set to: $PYTHONPATH"

# ----------------------------------------------------
# Path setup (both halves of NHANES dataset)
# ----------------------------------------------------
DATA_ROOT_1="/scratch/besp/shared_data/NHANES/patient_data_final"
DATA_ROOT_2="/scratch/besp/shared_data/NHANES_v2/patient_data_final"
DATA_ROOT="${DATA_ROOT_1},${DATA_ROOT_2}"  # Comma-separated for dataloader
SPLIT_CSV="/u/sarahhjiang/motion_benchmark/nhanessplit.csv"
RUN_ID=$(date +%Y%m%d_%H%M%S)
OUTPUT_DIR="/u/sarahhjiang/pretraining/logs/patchtst_${RUN_ID}"
MODEL_SAVE_DIR="saved_models/nhanes/"

echo "Data root 1:   ${DATA_ROOT_1}"
echo "Data root 2:   ${DATA_ROOT_2}"
echo "Split CSV:     ${SPLIT_CSV}"
echo "Output dir:    ${OUTPUT_DIR}"
echo "Model save:    ${MODEL_SAVE_DIR}"

# Verify files exist
ls -ld "${DATA_ROOT_1}" || { echo "Data root 1 directory not found!"; exit 1; }
ls -ld "${DATA_ROOT_2}" || { echo "Data root 2 directory not found!"; exit 1; }
ls -l "${SPLIT_CSV}" || { echo "Split CSV file not found!"; exit 1; }
mkdir -p "${OUTPUT_DIR}"
mkdir -p "${MODEL_SAVE_DIR}"
mkdir -p /u/sarahhjiang/logs

# Wandb setup (optional - comment out if not using)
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
    import pandas as pd
    print("Pandas version:", pd.__version__)
    import pyarrow
    print("PyArrow version:", pyarrow.__version__)
except Exception as e:
    print("Import check:", e)
EOF

# ----------------------------------------------------
# Training config
# ----------------------------------------------------
CONTEXT_POINTS=1200        # 1 minute at 20Hz
MIN_FILES=10               # Use 10 consecutive 1-min files (10 minutes total)
PATCH_LEN=40               # ~2 seconds at 20Hz
STRIDE=40                  # Non-overlapping patches
MASK_RATIO=0.4            # Mask 40% of patches
BATCH_SIZE=512
NUM_WORKERS=0             # Use 0 for file caching to work (cache persists in main process)
EPOCHS=100
LR=1e-4

# Model architecture
N_LAYERS=3
N_HEADS=16
D_MODEL=128
D_FF=256
DROPOUT=0.2

echo ""
echo "Training Configuration:"
echo "  Context: ${CONTEXT_POINTS} points (1 min at 20Hz)"
echo "  Sequence: ${MIN_FILES} files (10 min)"
echo "  Patch: ${PATCH_LEN}, Stride: ${STRIDE}"
echo "  Mask ratio: ${MASK_RATIO}"
echo "  Batch size: ${BATCH_SIZE}"
echo "  Epochs: ${EPOCHS}"
echo "  Learning rate: ${LR}"
echo "  Model: ${N_LAYERS} layers, ${N_HEADS} heads, d_model=${D_MODEL}"
echo ""

echo "Starting NHANES PatchTST pretraining..."
export PYTORCH_CUDA_ALLOC_CONF=expandable_segments:True

python -u model.py \
    --data_root "${DATA_ROOT}" \
    --split_csv "${SPLIT_CSV}" \
    --context_points ${CONTEXT_POINTS} \
    --min_files_per_sequence ${MIN_FILES} \
    --patch_len ${PATCH_LEN} \
    --stride ${STRIDE} \
    --mask_ratio ${MASK_RATIO} \
    --batch_size ${BATCH_SIZE} \
    --num_workers ${NUM_WORKERS} \
    --n_epochs ${EPOCHS} \
    --lr ${LR} \
    --n_layers ${N_LAYERS} \
    --n_heads ${N_HEADS} \
    --d_model ${D_MODEL} \
    --d_ff ${D_FF} \
    --dropout ${DROPOUT} \
    --head_dropout ${DROPOUT} \
    --scaler standard \
    --model_id nhanes_patchtst_v1 \
    --save_dir "${MODEL_SAVE_DIR}" \
    --gpu 0 \
    --use_wandb

echo ""
echo "Training job completed successfully at $(date)."
