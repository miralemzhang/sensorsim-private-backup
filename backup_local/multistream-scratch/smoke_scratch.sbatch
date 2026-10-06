#!/bin/bash
#SBATCH --job-name=scratch_e2e_smoke
#SBATCH --output=/work/hdd/bgbj/miralemzhang/multistream-scratch/scratch_e2e_smoke_%j.out
#SBATCH --time=00:40:00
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

# tiny schedule so the whole grid finishes fast; keeps epochs==warmup+cosine.
TINY="multistream.training.epochs=4 multistream.training.scheduler.warmup_epochs=1 multistream.training.scheduler.cosine_epochs=3 multistream.training.early_stopping.min_epochs=2 multistream.training.early_stopping.patience=10"

echo "===== [0] UNIT test package ====="
python "$PKG_DIR/smoke_scratch_unit.py" || echo ">>> UNIT FAILED"

run () {  # $1=model $2=tag $3...=extra dotlist
  local model="$1"; local tag="$2"; shift 2
  echo "===== [e2e] $model $tag ====="
  python -m ts_ssl.scripts.run_multistream_full_finetune \
    --config "$REPO_ROOT/ts_ssl/config/multistream_full_finetune.yaml" \
    --config "$DS" \
    --config "$PKG_DIR/configs/scratch/${model}.yaml" \
    --dataset-factory "$FACT" \
    --output-dir "/work/hdd/bgbj/miralemzhang/multistream_scratch_out/smoke_${model}_${tag}" \
    $TINY "$@" 2>&1 | tail -6 || echo ">>> $model $tag FAILED"
}

for m in tinyhar attend deepconvlstm cnn1d transformer; do
  run "$m" real_only multistream.dataset.mode=real_only
done

# alignment paths (need domain labels)
run tinyhar mix_coral multistream.dataset.mode=real_plus_sim multistream.dataset.sim_ratio=1.0 multistream.dataset.return_domain=true multistream.training.coral_lambda=10
run tinyhar mix_dann  multistream.dataset.mode=real_plus_sim multistream.dataset.sim_ratio=1.0 multistream.dataset.return_domain=true multistream.training.dann_lambda=1

echo "===== SCRATCH E2E SMOKE DONE ====="
