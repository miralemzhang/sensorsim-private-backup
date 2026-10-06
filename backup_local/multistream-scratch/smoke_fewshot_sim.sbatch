#!/bin/bash
#SBATCH --job-name=scratch_fewshot_smoke
#SBATCH --output=/work/hdd/bgbj/miralemzhang/multistream-scratch/scratch_fewshot_smoke_%j.out
#SBATCH --time=00:30:00
#SBATCH --partition=ghx4
#SBATCH --gres=gpu:1
#SBATCH --nodes=1
#SBATCH --ntasks=1
#SBATCH --cpus-per-task=8
#SBATCH --mem=128G
set -uo pipefail

REPO_ROOT=/projects/besp/miralemzhang/SensorSim-multistream
PKG_DIR=/work/hdd/bgbj/miralemzhang/multistream-scratch
DS=$REPO_ROOT/ts_ssl/config/datasets/opp_g.yaml
FACT=ts_ssl.eval.multistream_datasets:build_multistream_loaders

if command -v module >/dev/null 2>&1; then module load python/miniforge3_pytorch/2.12.0; fi
cd "$REPO_ROOT"
export PYTHONPATH="$REPO_ROOT:$PKG_DIR:$HOME/.local/lib/python3.12/site-packages:${PYTHONPATH:-}"

TINY="multistream.training.epochs=4 multistream.training.scheduler.warmup_epochs=1 multistream.training.scheduler.cosine_epochs=3 multistream.training.early_stopping.min_epochs=2 multistream.training.early_stopping.patience=10"

run () {  # $1=tag $2...=extra dotlist
  local tag="$1"; shift
  echo "===== [fewshot] tinyhar $tag ====="
  python -m ts_ssl.scripts.run_multistream_full_finetune \
    --config "$REPO_ROOT/ts_ssl/config/multistream_full_finetune.yaml" \
    --config "$DS" \
    --config "$PKG_DIR/configs/scratch/tinyhar.yaml" \
    --dataset-factory "$FACT" \
    --output-dir "/work/hdd/bgbj/miralemzhang/multistream_scratch_out/smoke_fewshot_${tag}" \
    $TINY "$@" 2>&1 | grep -E "\[multistream_datasets\]|epoch=001|done: |Error|Traceback" | tail -8 \
    || echo ">>> $tag FAILED"
}

# few-shot real baseline: keep 10% of real train
run real10 multistream.dataset.mode=real_only multistream.dataset.real_frac=0.1

# few-shot real (10%) + sim fill (ratio measured vs FULL real train size)
run real10_sim2 multistream.dataset.mode=real_plus_sim multistream.dataset.real_frac=0.1 multistream.dataset.sim_ratio=2.0 multistream.dataset.return_domain=true

# few-shot real (10%) + sim + CORAL
run real10_sim2_coral multistream.dataset.mode=real_plus_sim multistream.dataset.real_frac=0.1 multistream.dataset.sim_ratio=2.0 multistream.dataset.return_domain=true multistream.training.coral_lambda=10

echo "===== FEWSHOT SIM SMOKE DONE ====="
