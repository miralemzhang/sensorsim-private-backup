#!/bin/bash
#SBATCH --job-name=joint-pretrain
#SBATCH --account=bijv-dtai-gh
#SBATCH --partition=ghx4
#SBATCH --nodes=1
#SBATCH --gpus-per-node=2
#SBATCH --ntasks-per-node=1
#SBATCH --cpus-per-task=32
#SBATCH --mem=120G
#SBATCH --time=24:00:00
#SBATCH --output=/work/nvme/besp/miralemzhang/joint_code/logs/%x_%j.out
#SBATCH --error=/work/nvme/besp/miralemzhang/joint_code/logs/%x_%j.err

# Joint PPDA+HML 22lk pretrain. Must cd to joint_code so local data.py is used.
#   RUN_TAG   joint_random_0901 | joint_6x_0901
#   EXPAND    0=random line  1=every caption line
set -euo pipefail
RUN_TAG="${RUN_TAG:?set RUN_TAG}"
EXPAND="${EXPAND:?set EXPAND}"
RESUME="${RESUME:-0}"
DATA_PATH="/work/nvme/besp/miralemzhang/joint_pool_22lk"
SPLIT_FILE="${DATA_PATH}/splits_clip.json"
TEXT_MODE=full
VAL_MODE=step
NUM_EPOCHS=100
BATCH=64
WEIGHT_DECAY=0.2
WARMUP_RATIO=0.05
LOG=999
GPUS=2

module load python/miniforge3_pytorch/2.12.0
export PYTHONPATH="/u/miralemzhang/.local/lib/python3.12/site-packages:${PYTHONPATH:-}"
export WANDB_MODE=offline
export OMP_NUM_THREADS=8
cd /work/nvme/besp/miralemzhang/joint_code
mkdir -p logs checkpoint

python -c "import torch,clip; print('torch',torch.__version__,'GPU',torch.cuda.get_device_name(0),'clip OK')"
python -c "import data, os; print('data.py', os.path.realpath(data.__file__))"
echo "run_tag=$RUN_TAG expand=$EXPAND resume=$RESUME val_mode=$VAL_MODE ep=$NUM_EPOCHS batch=$BATCH gpus=$GPUS wd=$WEIGHT_DECAY sched=cosine"
echo "data=$DATA_PATH split=$SPLIT_FILE"
python - <<PY
import json
sp=json.load(open("$SPLIT_FILE"))
print("split counts", {k: len(sp[k]) for k in ("train","val","test")})
assert len(sp["train"])==903570 and len(sp["val"])==69090
print("sources.json exists", open("$DATA_PATH/sources.json").read()[:80])
PY

torchrun --standalone --nproc_per_node="$GPUS" pretrain.py \
    --run_tag "$RUN_TAG" \
    --data_path "$DATA_PATH" \
    --split_file "$SPLIT_FILE" \
    --text_mode "$TEXT_MODE" \
    --expand_rephrases "$EXPAND" \
    --val_mode "$VAL_MODE" \
    --sample 1 \
    --num_epochs "$NUM_EPOCHS" --log "$LOG" \
    --padding_size 200 --batch_size "$BATCH" --temperature 0.1 \
    --weight_decay "$WEIGHT_DECAY" --scheduler cosine --warmup_ratio "$WARMUP_RATIO" \
    --aug 1 --gyro 0 --stft 0 \
    --mmfit_wrist_only 1 \
    --resume "$RESUME"

echo "=== Done (exit $?) ==="
ls -lh checkpoint/"$RUN_TAG"/ 2>/dev/null
