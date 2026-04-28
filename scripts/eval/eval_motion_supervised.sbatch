#!/bin/bash
#SBATCH --job-name=eval_motion_supervised
#SBATCH --output=/u/zongzhex/motion_benchmark_downstream/logs/supervised/%x_%j.out
#SBATCH --time=2:00:00
#SBATCH --partition=ghx4-interactive
#SBATCH --account=bfsv-dtai-gh
#SBATCH --gres=gpu:1
#SBATCH --nodes=1
#SBATCH --ntasks=1
#SBATCH --cpus-per-task=8
#SBATCH --mem=128G

set -euo pipefail

: "${MODEL:?MODEL env var (cnn|vit) is required}"

# Keep eval jobs independent of user-level Conda config.
export CONDARC=/dev/null
export CONDA_NO_PLUGINS=true

REPO_ROOT="/u/zongzhex/motion_benchmark_downstream"
PRESET="${PRESET:-small}"
PYTHON_BIN="${PYTHON_BIN:-/u/zongzhex/.conda/envs/motion/bin/python}"

BATCH_SIZE="${BATCH_SIZE:-1024}"
SPLIT_DIR="${SPLIT_DIR:-$REPO_ROOT/ts_ssl/eval/splits_30s_stride1s}"
DATA_ROOT="${DATA_ROOT:-/work/hdd/besp/shared_data/motionFM_full_data,/work/hdd/besp/shared_data/MotionFM_full_data}"
DATASETS="${DATASETS:-[wisdm,FoGTurning,OdayFoG,daphnet_fog,HHAR,OpportunityUCIDataset,Recofit,wear_dataset,harth,har70plus,MHEALTHDATASET,PAMAP2_Dataset]}"

EPOCHS="${EPOCHS:-200}"
LR="${LR:-2e-5}"
WD="${WD:-0.1}"
ES_PATIENCE="${ES_PATIENCE:-20}"
ES_WARMUP="${ES_WARMUP:-30}"
ES_MIN_EPOCHS="${ES_MIN_EPOCHS:-50}"
CB_SCHEME="${CB_SCHEME:-inv_sqrt}"

EXTRA_ARGS="${EXTRA_ARGS:-}"

echo "host:    $(hostname)"
echo "job:     ${SLURM_JOB_ID:-unset}"
echo "name:    ${SLURM_JOB_NAME:-unset}"
echo "model:   $MODEL"
echo "preset:  $PRESET"
echo "split:   $SPLIT_DIR"
echo "datasets:$DATASETS"
echo "python:  $PYTHON_BIN"
echo "start:   $(date -Is)"

if [[ "$MODEL" != "cnn" && "$MODEL" != "vit" ]]; then
  echo "ERROR: MODEL must be cnn or vit" >&2
  exit 2
fi
if [[ ! -x "$PYTHON_BIN" ]]; then
  echo "ERROR: PYTHON_BIN is not executable: $PYTHON_BIN" >&2
  exit 1
fi
if [[ ! -d "$SPLIT_DIR" && ! -f "$SPLIT_DIR" ]]; then
  echo "ERROR: split path not found: $SPLIT_DIR" >&2
  exit 1
fi

module purge
module load cuda/12.2.0
export PYTHONNOUSERSITE=1

cd "$REPO_ROOT"
export PYTHONPATH="$REPO_ROOT:${PYTHONPATH:-}"
export PATH="$(dirname "$PYTHON_BIN"):${PATH:-}"

OUT_BASE="$REPO_ROOT/logs/supervised/motion_supervised__${MODEL}__${SLURM_JOB_ID:-local}"
mkdir -p "$OUT_BASE"
echo "model: $MODEL"      > "$OUT_BASE/run_meta.txt"
echo "split: $SPLIT_DIR" >> "$OUT_BASE/run_meta.txt"
nvidia-smi || true

COMMON_ARGS=(
  --config "$REPO_ROOT/ts_ssl/config/default.yaml"
  --config "$REPO_ROOT/ts_ssl/config/presets/${PRESET}.yaml"
  --model "$MODEL"
  --out-dir "$OUT_BASE"
  logging.wandb.enabled=false
  data.window_sec=30 data.hz=20 data.axes=3
  eval_motion.window_sec=30 eval_motion.sampling_rate=20
  eval_motion.extra_eval_window_secs=[]
  eval_motion.split_dirs_by_window_sec=null
  eval_motion.split_path_or_dir="$SPLIT_DIR"
  eval_motion.mode=overlap
  eval_motion.overlap_stride_samples=20
  eval_motion.allow_oob_splits=true
  eval_motion.datasets="$DATASETS"
  eval_motion.preload=true
  eval_motion.data_root="$DATA_ROOT"
  eval_motion.linear_probe.num_workers=8
  eval_motion.linear_probe.prefetch_factor=4
  trainer.accelerator=cuda trainer.devices=1 trainer.strategy=auto
  trainer.precision=32-true
  eval_motion.supervised.use_frozen_splits=true
  eval_motion.supervised.frozen_splits_dir="$SPLIT_DIR"
  eval_motion.supervised.allow_oob_frozen_splits=true
  eval_motion.supervised.epochs="$EPOCHS"
  eval_motion.supervised.lr="$LR"
  eval_motion.supervised.weight_decay="$WD"
  eval_motion.supervised.batch_size="$BATCH_SIZE"
  eval_motion.supervised.num_workers=8
  eval_motion.supervised.prefetch_factor=4
  eval_motion.supervised.class_balanced_loss=true
  eval_motion.supervised.class_weight_scheme="$CB_SCHEME"
  eval_motion.supervised.early_stopping.enabled=true
  eval_motion.supervised.early_stopping.patience="$ES_PATIENCE"
  eval_motion.supervised.early_stopping.min_delta=0.0
  eval_motion.supervised.early_stopping.warmup_epochs="$ES_WARMUP"
  eval_motion.supervised.early_stopping.min_epochs="$ES_MIN_EPOCHS"
  eval_motion.supervised.save_after_each_dataset=true
  checkpointing.run_dir="$OUT_BASE"
)

EXTRA_ARG_ARR=()
if [[ -n "$EXTRA_ARGS" ]]; then
  read -r -a EXTRA_ARG_ARR <<<"$EXTRA_ARGS"
fi

set -x
"$PYTHON_BIN" -m ts_ssl.eval.run_motion_supervised_baseline_cli \
  "${COMMON_ARGS[@]}" \
  "${EXTRA_ARG_ARR[@]}" \
  > "$OUT_BASE/stdout.log" 2> "$OUT_BASE/stderr.log"
set +x

echo "done:    $(date -Is)"
echo "outputs: $OUT_BASE"
