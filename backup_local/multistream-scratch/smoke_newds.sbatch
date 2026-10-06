#!/bin/bash
#SBATCH --job-name=smoke_newds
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
SMOKE="/work/hdd/bgbj/miralemzhang/multistream_scratch_out/smoke_newds"
BASE="$REPO_ROOT/ts_ssl/config/multistream_full_finetune.yaml"
DSDIR="$PKG_DIR/configs/datasets"    # new-dataset configs live here (on /work)

module load python/miniforge3_pytorch/2.12.0
cd "$REPO_ROOT"
export PYTHONPATH="$REPO_ROOT:$PKG_DIR:$HOME/.local/lib/python3.12/site-packages:${PYTHONPATH:-}"
mkdir -p "$SMOKE"

COMMON="multistream.training.epochs=6 multistream.training.scheduler.warmup_epochs=1 multistream.training.scheduler.cosine_epochs=5 multistream.training.early_stopping.min_epochs=1 multistream.training.early_stopping.patience=3 multistream.dataset.seed=0 multistream.training.seed=0"

run() {  # $1=dataset-cfg  $2=model-cfg  $3=out-subdir ; rest = overrides
  local dscfg="$1" scfg="$2" out="$SMOKE/$3"; shift 3
  echo "############ RUN -> $out"
  python -m ts_ssl.scripts.run_multistream_full_finetune \
    --config "$BASE" --config "$dscfg" --config "$scfg" \
    --dataset-factory "ts_ssl.eval.multistream_datasets:build_multistream_loaders" \
    --output-dir "$out" \
    $COMMON "$@" 2>&1
  echo "############ EXIT=$? for $out"
}

# ---- UCIHAR (K=1, 3-channel early fusion): sweep ALL 5 scratch models ----
for M in cnn1d deepconvlstm transformer tinyhar attend; do
  DSCFG="$DSDIR/ucihar.yaml"; SCFG="$PKG_DIR/configs/scratch/${M}.yaml"
  PT="$SMOKE/ucihar_${M}_pt/best_joint_model.pt"
  run "$DSCFG" "$SCFG" "ucihar_${M}_pt" \
    multistream.dataset.mode=sim_only multistream.dataset.sim_max_train=800 \
    "multistream.dataset.sim_root_hml=$HML"
  run "$DSCFG" "$SCFG" "ucihar_${M}_ft_k5" \
    multistream.dataset.mode=real_only multistream.dataset.real_shots=5 \
    "multistream.scratch.init_from=$PT" multistream.scratch.freeze_backbone=false
done

# ---- Shoaib (K=5): one model end-to-end ----
run "$DSDIR/shoaib.yaml" "$PKG_DIR/configs/scratch/cnn1d.yaml" "shoaib_cnn1d_pt" \
  multistream.dataset.mode=sim_only multistream.dataset.sim_max_train=800 \
  "multistream.dataset.sim_root_hml=$HML"
run "$DSDIR/shoaib.yaml" "$PKG_DIR/configs/scratch/cnn1d.yaml" "shoaib_cnn1d_ft_k5" \
  multistream.dataset.mode=real_only multistream.dataset.real_shots=5 \
  "multistream.scratch.init_from=$SMOKE/shoaib_cnn1d_pt/best_joint_model.pt" \
  multistream.scratch.freeze_backbone=false

# ---- w-HAR (K=1, fs=250 resample path): one model end-to-end ----
run "$DSDIR/whar.yaml" "$PKG_DIR/configs/scratch/cnn1d.yaml" "whar_cnn1d_pt" \
  multistream.dataset.mode=sim_only multistream.dataset.sim_max_train=800 \
  "multistream.dataset.sim_root_hml=$HML"
run "$DSDIR/whar.yaml" "$PKG_DIR/configs/scratch/cnn1d.yaml" "whar_cnn1d_ft_k5" \
  multistream.dataset.mode=real_only multistream.dataset.real_shots=5 \
  "multistream.scratch.init_from=$SMOKE/whar_cnn1d_pt/best_joint_model.pt" \
  multistream.scratch.freeze_backbone=false

echo "ALL_SMOKE_NEWDS_DONE"
