#!/bin/bash
#SBATCH --job-name=smoke_pt_ft
#SBATCH --time=00:30:00
#SBATCH --partition=ghx4
#SBATCH --gres=gpu:1
#SBATCH --nodes=1
#SBATCH --ntasks=1
#SBATCH --cpus-per-task=8
#SBATCH --mem=64G
set -uo pipefail

REPO_ROOT="/projects/besp/miralemzhang/SensorSim-multistream"
PKG_DIR="/work/hdd/bgbj/miralemzhang/multistream-scratch"
HML="/work/nvme/besp/miralemzhang/hml3d_data_hml22_labeled"
SMOKE="/work/hdd/bgbj/miralemzhang/multistream_scratch_out/smoke_ptft"
DS="mhealth"; MODEL="cnn1d"
DSCFG="$REPO_ROOT/ts_ssl/config/datasets/${DS}.yaml"
SCFG="$PKG_DIR/configs/scratch/${MODEL}.yaml"
BASE="$REPO_ROOT/ts_ssl/config/multistream_full_finetune.yaml"

module load python/miniforge3_pytorch/2.12.0
cd "$REPO_ROOT"
export PYTHONPATH="$REPO_ROOT:$PKG_DIR:$HOME/.local/lib/python3.12/site-packages:${PYTHONPATH:-}"
mkdir -p "$SMOKE"

# short-epoch overrides (epochs == warmup + cosine)
COMMON="multistream.training.epochs=6 multistream.training.scheduler.warmup_epochs=1 multistream.training.scheduler.cosine_epochs=5 multistream.training.early_stopping.min_epochs=1 multistream.training.early_stopping.patience=3 multistream.dataset.seed=0 multistream.training.seed=0"

run() {  # $1=output subdir ; rest = overrides
  local out="$SMOKE/$1"; shift
  echo "############ RUN -> $out"
  python -m ts_ssl.scripts.run_multistream_full_finetune \
    --config "$BASE" --config "$DSCFG" --config "$SCFG" \
    --dataset-factory "ts_ssl.eval.multistream_datasets:build_multistream_loaders" \
    --output-dir "$out" \
    $COMMON "$@" 2>&1
  echo "############ EXIT=$? for $out"
}

PT="$SMOKE/pretrain_r200/best_joint_model.pt"

# (1) Stage-1: supervised sim pretrain @200% of real (mhealth 361 -> 722), joint pool
run "pretrain_r200" \
  multistream.dataset.mode=sim_only \
  multistream.dataset.sim_max_train=722 \
  "multistream.dataset.sim_root_hml=$HML"

# (2) Stage-2a: real 5-shot full finetune from the pretrain init
run "ft_fullft_k5" \
  multistream.dataset.mode=real_only \
  multistream.dataset.real_shots=5 \
  "multistream.scratch.init_from=$PT" \
  multistream.scratch.freeze_backbone=false

# (3) Stage-2b: real 5-shot linear-probe (frozen backbone) from the pretrain init
run "ft_lp_k5" \
  multistream.dataset.mode=real_only \
  multistream.dataset.real_shots=5 \
  "multistream.scratch.init_from=$PT" \
  multistream.scratch.freeze_backbone=true

# (4) Baseline: real 5-shot from scratch (no pretrain) -- must share the k-shot draw
run "realonly_k5" \
  multistream.dataset.mode=real_only \
  multistream.dataset.real_shots=5

echo "ALL_SMOKE_DONE"
