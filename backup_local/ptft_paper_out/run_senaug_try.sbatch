#!/bin/bash
# Shoaib paper-pool retry.
# cnn1d k=20 and k=full: senaug pretrain, then GroupNorm full-ft (same FT as the blue method).
# resnet1d k=5,10,20: senaug pretrain, vanilla full-ft, and mask the sim-only downstairs logit.
# Does not touch the original ptft_paper_out/{pt,ft} orange-line runs.
#SBATCH --job-name=paper_senaug
#SBATCH --account=bijv-dtai-gh
#SBATCH --partition=ghx4-interactive
#SBATCH --time=02:00:00
#SBATCH --gres=gpu:1
#SBATCH --nodes=1
#SBATCH --ntasks=1
#SBATCH --cpus-per-task=8
#SBATCH --mem=64G
#SBATCH --output=/work/nvme/besp/miralemzhang/ptft_paper_out/logs/%x_%j.out
set -euo pipefail
unset PTFT_BACKBONE_LR || true
unset PTFT_MASK_CLASSES || true

WHICH="${1:?cnn|resnet}"
REPO_ROOT="${REPO_ROOT:-/projects/besp/miralemzhang/SensorSim-multistream}"
PKG_DIR="${PKG_DIR:-/work/hdd/bgbj/miralemzhang/multistream-scratch}"
OUT_ROOT="${OUT_ROOT:-/work/nvme/besp/miralemzhang/ptft_paper_out/senaug_try}"
PPDA="${PPDA:-/work/hdd/besp/miralemzhang/joint_pool_auto/paper/ppda}"
HML="${HML:-/work/hdd/besp/miralemzhang/joint_pool_auto/paper/hml}"
CAP="${CAP:-26464}"
PLAIN="ts_ssl.eval.multistream_datasets:build_multistream_loaders"
AUG="ts_ssl_scratch.sim_sensor_aug:build_sim_aug_loaders"
DS_CFG="$PKG_DIR/configs/datasets/shoaib.yaml"

mkdir -p "$OUT_ROOT" /work/nvme/besp/miralemzhang/ptft_paper_out/logs
cd "$REPO_ROOT"
if command -v module >/dev/null 2>&1; then
  module load "${ENV_MODULE:-python/miniforge3_pytorch/2.12.0}"
fi
export PYTHONPATH="$REPO_ROOT:$PKG_DIR:$HOME/.local/lib/python3.12/site-packages:${PYTHONPATH:-}"
unset PTFT_BACKBONE_LR || true
unset PTFT_MASK_CLASSES || true

[[ -f "$DS_CFG" ]] || { echo "missing $DS_CFG" >&2; exit 1; }
[[ -d "$PPDA/sim" && -f "$PPDA/manifest.json" ]] || { echo "bad paper PPDA" >&2; exit 1; }
[[ -d "$HML/sim" && -f "$HML/manifest.json" ]] || { echo "bad paper HML" >&2; exit 1; }

run_one() {
  local tag="$1" scratch="$2" factory="$3"
  shift 3
  local out="$OUT_ROOT/$tag"
  mkdir -p "$out"
  if [[ -f "$out/metadata.json" ]] && python - "$out/metadata.json" <<'PY'
import json, math, sys
x = float(json.load(open(sys.argv[1])).get("metrics", {}).get("f1_macro"))
sys.exit(0 if math.isfinite(x) else 1)
PY
  then
    echo "[skip] $tag"
    return 0
  fi
  echo "===== $tag mask=${PTFT_MASK_CLASSES:-} hook=${PTFT_BACKBONE_LR:-} ====="
  python -m ts_ssl.scripts.run_multistream_full_finetune \
    --config "$REPO_ROOT/ts_ssl/config/multistream_full_finetune.yaml" \
    --config "$DS_CFG" \
    --config "$scratch" \
    --dataset-factory "$factory" \
    --output-dir "$out" \
    "$@"
}

echo "[senaug-try] which=$WHICH cap=$CAP PPDA=$PPDA HML=$HML"
python - <<'PY'
import torch
print("[senaug-try] gpu", torch.cuda.is_available(), torch.cuda.get_device_name(0) if torch.cuda.is_available() else None)
PY

if [[ "$WHICH" == "cnn" ]]; then
  SCRATCH="$PKG_DIR/configs/scratch/cnn1d_gn.yaml"
  unset PTFT_MASK_CLASSES || true
  run_one "pt/shoaib_cnn1d_gn_senaug" "$SCRATCH" "$AUG" \
    multistream.dataset.mode=sim_only \
    multistream.dataset.sim_max_train="$CAP" \
    multistream.dataset.sim_root="$PPDA" \
    multistream.dataset.sim_root_hml="$HML" \
    multistream.dataset.seed=0 \
    multistream.training.seed=0
  PT="$OUT_ROOT/pt/shoaib_cnn1d_gn_senaug/best_joint_model.pt"
  [[ -f "$PT" ]] || { echo "missing $PT" >&2; exit 1; }
  for k in 20 full; do
    if [[ "$k" == "full" ]]; then
      KARG="multistream.dataset.real_frac=1.0"
    else
      KARG="multistream.dataset.real_shots=$k"
    fi
    unset PTFT_MASK_CLASSES || true
    run_one "ft/shoaib_cnn1d_k${k}_gn_senaug" "$SCRATCH" "$PLAIN" \
      multistream.dataset.mode=real_only \
      "$KARG" \
      "multistream.scratch.init_from=$PT" \
      multistream.scratch.freeze_backbone=false \
      multistream.scratch.reinit_head=true \
      multistream.dataset.seed=0 \
      multistream.training.seed=0 \
      multistream.dataset.sim_root="$PPDA" \
      multistream.dataset.sim_root_hml="$HML"
  done
elif [[ "$WHICH" == "resnet" ]]; then
  SCRATCH="$PKG_DIR/configs/scratch/resnet1d.yaml"
  unset PTFT_MASK_CLASSES || true
  run_one "pt/shoaib_resnet1d_senaug" "$SCRATCH" "$AUG" \
    multistream.dataset.mode=sim_only \
    multistream.dataset.sim_max_train="$CAP" \
    multistream.dataset.sim_root="$PPDA" \
    multistream.dataset.sim_root_hml="$HML" \
    multistream.dataset.seed=0 \
    multistream.training.seed=0
  PT="$OUT_ROOT/pt/shoaib_resnet1d_senaug/best_joint_model.pt"
  [[ -f "$PT" ]] || { echo "missing $PT" >&2; exit 1; }
  for k in 5 10 20; do
    export PTFT_MASK_CLASSES=6
    run_one "ft/shoaib_resnet1d_k${k}_vanilla_senaug" "$SCRATCH" "$PLAIN" \
      multistream.dataset.mode=real_only \
      "multistream.dataset.real_shots=$k" \
      "multistream.scratch.init_from=$PT" \
      multistream.scratch.freeze_backbone=false \
      multistream.scratch.reinit_head=true \
      multistream.dataset.seed=0 \
      multistream.training.seed=0 \
      multistream.dataset.sim_root="$PPDA" \
      multistream.dataset.sim_root_hml="$HML"
    unset PTFT_MASK_CLASSES || true
  done
else
  echo "which must be cnn or resnet" >&2
  exit 1
fi

echo "[done] which=$WHICH OUT_ROOT=$OUT_ROOT"
python - <<PY
import json, math
from pathlib import Path
root = Path("$OUT_ROOT")
for p in sorted(root.glob("*/*/metadata.json")):
    m = json.loads(p.read_text())
    f1 = float(m["metrics"]["f1_macro"])
    assert math.isfinite(f1)
    sc = m["resolved_config"]["multistream"]
    print(f"{p.parent.relative_to(root)} f1={f1:.4f} model={sc['scratch']['model']} mode={sc['dataset']['mode']} roots_ok={'paper/ppda' in sc['dataset']['sim_root'] and 'paper/hml' in sc['dataset'].get('sim_root_hml','')}")
PY
