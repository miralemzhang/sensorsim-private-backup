#!/bin/bash
#SBATCH --job-name=eval_motion
#SBATCH --output=/u/zongzhex/motion_benchmark_downstream/logs/%x_%j.out
#SBATCH --time=2:00:00
#SBATCH --partition=ghx4-interactive
#SBATCH --account=bfsv-dtai-gh
#SBATCH --gres=gpu:1
#SBATCH --nodes=1
#SBATCH --ntasks=1
#SBATCH --cpus-per-task=8
#SBATCH --mem=128G

# ============================================================================
# Reusable evaluation entry point for motion downstream tasks.
#
# Single-GPU pipeline. Default precision is fp32 for comparable FF behavior.
#
# Required env vars (passed via `sbatch --export=...`):
#   METHOD      simclr | dino | ar_transformer | ar_gru | patchtst | relcon | ssl_wearables
#   MODE        linear_probe | full_finetune
#   CKPT_PATH   absolute path to last.ckpt to evaluate
#
# Optional env vars:
#   PRESET                  small (default)
#   BATCH_SIZE              LP batch size, default 2048
#   FT_BATCH_SIZE           FF batch size, default 1024 (smaller than LP because
#                           FF holds an autograd graph in GPU memory)
#   SPLIT_DIR               <repo>/ts_ssl/eval/splits_30s_stride1s (default)
#   DATA_ROOT               MotionFM data root paths (default below)
#   DATASETS                comma-separated list inside [], default below
#   FT_EPOCHS               max FF epochs (default 200)
#   LP_EPOCHS               max LP epochs (default 200)
#   FT_LR                   FF lr (default 1e-4)
#   FT_WD                   FF weight decay (default 0.05)
#   FT_ES_PATIENCE          FF early-stop patience (default 20)
#   FT_ES_WARMUP            FF early-stop warmup (default 30)
#   FT_ES_MIN_EPOCHS        FF early-stop min epochs floor (default 50)
#   LP_ES_PATIENCE          LP early-stop patience; if set enables LP ES
#   LP_ES_WARMUP            LP early-stop warmup (default 0)
#   LP_ES_MIN_EPOCHS        LP early-stop min epochs floor (default 0)
#   FT_LR_SCHEDULER         Enable FF per-step warmup+cosine LR scheduler (default false)
#   FT_LR_WARMUP_EPOCHS     FF scheduler warmup epochs when enabled (default 0).
#                           Finetuning a pretrained backbone with AdamW does not
#                           need warmup, and warmup actively hurts datasets whose
#                           best val_loss is reached in the first few epochs.
#   FT_LR_COSINE_EPOCHS     Cosine decay horizon in epochs when scheduler is on
#                           (default = FT_ES_MIN_EPOCHS + FT_ES_PATIENCE = 70).
#                           Setting this to the realistic finetuning budget keeps
#                           the cosine actually decaying before early stopping
#                           fires, instead of barely moving when total_steps was
#                           computed from FT_EPOCHS=200.
#   LR_MIN_RATIO            Final LR ratio for cosine decay (default 0.01)
#   LP_CB_SCHEME            LP class-balanced CE scheme (default inv_sqrt;
#                           options: inv_freq, inv_sqrt). inv_sqrt compresses
#                           the weight range substantially (e.g. ~5.5x vs 19x
#                           on a 95/5 binary) while keeping the directional fix.
#   FT_CB_SCHEME            FF class-balanced CE scheme (default inv_sqrt)
#   PRECISION               trainer.precision (default 32-true)
#   OUT_ROOT                Output root (default <repo>/logs)
#   PYTHON_BIN              Python executable (default: motion env python)
#   EXTRA_ARGS              free-form Hydra overrides, space-separated
#                           ssl_wearables-only BN examples:
#                             eval_motion.ssl_wearables.finetune.batchnorm.mode=momentum
#                             eval_motion.ssl_wearables.finetune.batchnorm.momentum=0.01
#                             eval_motion.ssl_wearables.finetune.batchnorm.mode=freeze_after
#                             eval_motion.ssl_wearables.finetune.batchnorm.freeze_after_epochs=5
#
# Example direct submission (prefer the wrapper scripts in this dir):
#   sbatch --export=ALL,METHOD=simclr,MODE=full_finetune,\
#     CKPT_PATH=/work/hdd/bgbj/motion_checkpoints/simclr/last.ckpt \
#     scripts/eval/eval_motion.sbatch
# ============================================================================

set -euo pipefail

: "${METHOD:?METHOD env var (simclr|dino|ar_transformer|ar_gru|patchtst|relcon|ssl_wearables) is required}"
: "${MODE:?MODE env var (linear_probe|full_finetune) is required}"
: "${CKPT_PATH:?CKPT_PATH env var is required}"

# Some cluster nodes load Conda eagerly and may try to parse ~/.condarc before
# activation. Keep eval jobs independent of user-level Conda config.
export CONDARC=/dev/null
export CONDA_NO_PLUGINS=true

REPO_ROOT="/u/zongzhex/motion_benchmark_downstream"
PRESET="${PRESET:-small}"
BATCH_SIZE="${BATCH_SIZE:-2048}"
FT_BATCH_SIZE="${FT_BATCH_SIZE:-1024}"
SPLIT_DIR="${SPLIT_DIR:-$REPO_ROOT/ts_ssl/eval/splits_30s_stride1s}"
DATA_ROOT="${DATA_ROOT:-/work/hdd/besp/shared_data/motionFM_full_data,/work/hdd/besp/shared_data/MotionFM_full_data}"
DATASETS="${DATASETS:-[wisdm,FoGTurning,OdayFoG,daphnet_fog,HHAR,OpportunityUCIDataset,Recofit,wear_dataset,harth,har70plus,MHEALTHDATASET,PAMAP2_Dataset]}"
PRECISION="${PRECISION:-32-true}"
PYTHON_BIN="${PYTHON_BIN:-/u/zongzhex/.conda/envs/motion/bin/python}"
OUT_ROOT="${OUT_ROOT:-$REPO_ROOT/logs}"

LP_EPOCHS="${LP_EPOCHS:-200}"
FT_EPOCHS="${FT_EPOCHS:-200}"
FT_LR="${FT_LR:-1e-4}"
FT_WD="${FT_WD:-0.05}"
FT_ES_PATIENCE="${FT_ES_PATIENCE:-20}"
FT_ES_WARMUP="${FT_ES_WARMUP:-30}"
FT_ES_MIN_EPOCHS="${FT_ES_MIN_EPOCHS:-50}"

LP_ES_PATIENCE="${LP_ES_PATIENCE:-}"   # empty = ES disabled for LP
LP_ES_WARMUP="${LP_ES_WARMUP:-0}"
LP_ES_MIN_EPOCHS="${LP_ES_MIN_EPOCHS:-0}"

LP_CB_SCHEME="${LP_CB_SCHEME:-inv_sqrt}"
FT_CB_SCHEME="${FT_CB_SCHEME:-inv_sqrt}"
FT_LR_SCHEDULER="${FT_LR_SCHEDULER:-false}"
FT_LR_WARMUP_EPOCHS="${FT_LR_WARMUP_EPOCHS:-0}"
FT_LR_COSINE_EPOCHS="${FT_LR_COSINE_EPOCHS:-$(( FT_ES_MIN_EPOCHS + FT_ES_PATIENCE ))}"
LR_MIN_RATIO="${LR_MIN_RATIO:-0.01}"

EXTRA_ARGS="${EXTRA_ARGS:-}"

echo "host:    $(hostname)"
echo "job:     ${SLURM_JOB_ID:-unset}"
echo "name:    ${SLURM_JOB_NAME:-unset}"
echo "method:  $METHOD"
echo "mode:    $MODE"
echo "ckpt:    $CKPT_PATH"
echo "preset:  $PRESET"
echo "split:   $SPLIT_DIR"
echo "datasets:$DATASETS"
echo "start:   $(date -Is)"

if [[ ! -f "$CKPT_PATH" ]]; then
  echo "ERROR: missing checkpoint: $CKPT_PATH" >&2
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

OUT_BASE="$OUT_ROOT/motion_eval__${METHOD}__${MODE}__${SLURM_JOB_ID:-local}"
mkdir -p "$OUT_BASE"
echo "ckpt: $CKPT_PATH"      > "$OUT_BASE/run_meta.txt"
echo "split: $SPLIT_DIR"    >> "$OUT_BASE/run_meta.txt"
echo "method: $METHOD"      >> "$OUT_BASE/run_meta.txt"
echo "mode: $MODE"          >> "$OUT_BASE/run_meta.txt"
nvidia-smi || true

# Common base args. The split parameters are set defensively to avoid the
# historical default.yaml conflict where eval_motion.window_sec=10 would silently
# pick splits_10s/* even when data.window_sec=30 was overridden.
COMMON_ARGS=(
  --config "$REPO_ROOT/ts_ssl/config/default.yaml"
  --config "$REPO_ROOT/ts_ssl/config/methods/${METHOD}.yaml"
  --config "$REPO_ROOT/ts_ssl/config/presets/${PRESET}.yaml"
  run.stage=finetune
  run.ckpt_path="$CKPT_PATH"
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
  eval_motion.linear_probe.batch_size="$BATCH_SIZE"
  eval_motion.linear_probe.num_workers=8
  eval_motion.linear_probe.prefetch_factor=4
  trainer.accelerator=cuda trainer.devices=1 trainer.strategy=auto
  trainer.precision="$PRECISION"
  trainer.limit_val_batches=0 trainer.num_sanity_val_steps=0
  trainer.use_distributed_sampler=false
  checkpointing.run_dir="$OUT_BASE"
)

MODE_ARGS=()
if [[ "$MODE" == "linear_probe" ]]; then
  MODE_ARGS+=(
    eval_motion.finetune.mode=linear_probe
    eval_motion.linear_probe.epochs="$LP_EPOCHS"
    eval_motion.linear_probe.class_balanced_loss=true
    eval_motion.linear_probe.class_weight_scheme="$LP_CB_SCHEME"
  )
  if [[ -n "$LP_ES_PATIENCE" ]]; then
    MODE_ARGS+=(
      eval_motion.linear_probe.early_stopping.enabled=true
      eval_motion.linear_probe.early_stopping.patience="$LP_ES_PATIENCE"
      eval_motion.linear_probe.early_stopping.warmup_epochs="$LP_ES_WARMUP"
      eval_motion.linear_probe.early_stopping.min_epochs="$LP_ES_MIN_EPOCHS"
    )
  fi
elif [[ "$MODE" == "full_finetune" ]]; then
  MODE_ARGS+=(
    eval_motion.finetune.mode=full_finetune
    eval_motion.finetune.epochs="$FT_EPOCHS"
    eval_motion.finetune.lr="$FT_LR"
    eval_motion.finetune.weight_decay="$FT_WD"
    eval_motion.finetune.batch_size="$FT_BATCH_SIZE"
    eval_motion.finetune.class_balanced_loss=true
    eval_motion.finetune.class_weight_scheme="$FT_CB_SCHEME"
    eval_motion.finetune.scheduler.enabled="$FT_LR_SCHEDULER"
    eval_motion.finetune.scheduler.warmup_epochs="$FT_LR_WARMUP_EPOCHS"
    eval_motion.finetune.scheduler.cosine_epochs="$FT_LR_COSINE_EPOCHS"
    eval_motion.finetune.scheduler.min_lr_ratio="$LR_MIN_RATIO"
    eval_motion.finetune.early_stopping.enabled=true
    eval_motion.finetune.early_stopping.patience="$FT_ES_PATIENCE"
    eval_motion.finetune.early_stopping.min_delta=0.0
    eval_motion.finetune.early_stopping.warmup_epochs="$FT_ES_WARMUP"
    eval_motion.finetune.early_stopping.min_epochs="$FT_ES_MIN_EPOCHS"
  )
else
  echo "ERROR: unknown MODE=$MODE (expected linear_probe|full_finetune)" >&2
  exit 2
fi

# Read EXTRA_ARGS into an array (space-separated) so it expands properly.
EXTRA_ARG_ARR=()
if [[ -n "$EXTRA_ARGS" ]]; then
  read -r -a EXTRA_ARG_ARR <<<"$EXTRA_ARGS"
fi

set -x
"$PYTHON_BIN" -m ts_ssl.run \
  "${COMMON_ARGS[@]}" \
  "${MODE_ARGS[@]}" \
  "${EXTRA_ARG_ARR[@]}" \
  > "$OUT_BASE/stdout.log" 2> "$OUT_BASE/stderr.log"
set +x

echo "done:    $(date -Is)"
echo "outputs: $OUT_BASE"
