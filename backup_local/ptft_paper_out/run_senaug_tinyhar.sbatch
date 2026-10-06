#!/bin/bash
# TinyHAR paper-pool retry where orange is not above black.
# w-HAR full, Shoaib k=10 and k=20.
# senaug pretrain, then vanilla full-ft (the official-best method).
# Does not overwrite ptft_paper_out/{pt,ft}.
#SBATCH --job-name=th_senaug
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

REPO_ROOT="${REPO_ROOT:-/projects/besp/miralemzhang/SensorSim-multistream}"
PKG_DIR="${PKG_DIR:-/work/hdd/bgbj/miralemzhang/multistream-scratch}"
OUT_ROOT="${OUT_ROOT:-/work/nvme/besp/miralemzhang/ptft_paper_out/senaug_try}"
PPDA="${PPDA:-/work/hdd/besp/miralemzhang/joint_pool_auto/paper/ppda}"
HML="${HML:-/work/hdd/besp/miralemzhang/joint_pool_auto/paper/hml}"
CAP="${CAP:-26464}"
PLAIN="ts_ssl.eval.multistream_datasets:build_multistream_loaders"
AUG="ts_ssl_scratch.sim_sensor_aug:build_sim_aug_loaders"
SCRATCH="$PKG_DIR/configs/scratch/tinyhar.yaml"

mkdir -p "$OUT_ROOT" /work/nvme/besp/miralemzhang/ptft_paper_out/logs
cd "$REPO_ROOT"
if command -v module >/dev/null 2>&1; then
  module load "${ENV_MODULE:-python/miniforge3_pytorch/2.12.0}"
fi
export PYTHONPATH="$REPO_ROOT:$PKG_DIR:$HOME/.local/lib/python3.12/site-packages:${PYTHONPATH:-}"
unset PTFT_BACKBONE_LR || true
unset PTFT_MASK_CLASSES || true

[[ -f "$SCRATCH" ]] || { echo "missing $SCRATCH" >&2; exit 1; }
[[ -d "$PPDA/sim" && -f "$PPDA/manifest.json" ]] || { echo "bad paper PPDA" >&2; exit 1; }
[[ -d "$HML/sim" && -f "$HML/manifest.json" ]] || { echo "bad paper HML" >&2; exit 1; }

run_one() {
  local tag="$1" ds_cfg="$2" factory="$3"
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
  echo "===== $tag ====="
  python -m ts_ssl.scripts.run_multistream_full_finetune \
    --config "$REPO_ROOT/ts_ssl/config/multistream_full_finetune.yaml" \
    --config "$ds_cfg" \
    --config "$SCRATCH" \
    --dataset-factory "$factory" \
    --output-dir "$out" \
    "$@"
}

ft_from() {
  local ds="$1" k="$2" pt="$3" ds_cfg="$4"
  local karg
  if [[ "$k" == "full" ]]; then
    karg="multistream.dataset.real_frac=1.0"
  else
    karg="multistream.dataset.real_shots=$k"
  fi
  run_one "ft/${ds}_tinyhar_k${k}_vanilla_senaug" "$ds_cfg" "$PLAIN" \
    multistream.dataset.mode=real_only \
    "$karg" \
    "multistream.scratch.init_from=$pt" \
    multistream.scratch.freeze_backbone=false \
    multistream.scratch.reinit_head=true \
    multistream.dataset.seed=0 \
    multistream.training.seed=0 \
    multistream.dataset.sim_root="$PPDA" \
    multistream.dataset.sim_root_hml="$HML"
}

echo "[tinyhar-senaug] cap=$CAP"
python - <<'PY'
import torch
print("[tinyhar-senaug] gpu", torch.cuda.is_available(), torch.cuda.get_device_name(0) if torch.cuda.is_available() else None)
PY

WHAR_CFG="$PKG_DIR/configs/datasets/whar.yaml"
SH_CFG="$PKG_DIR/configs/datasets/shoaib.yaml"
[[ -f "$WHAR_CFG" && -f "$SH_CFG" ]] || { echo "missing dataset yaml" >&2; exit 1; }

run_one "pt/whar_tinyhar_senaug" "$WHAR_CFG" "$AUG" \
  multistream.dataset.mode=sim_only \
  multistream.dataset.sim_max_train="$CAP" \
  multistream.dataset.sim_root="$PPDA" \
  multistream.dataset.sim_root_hml="$HML" \
  multistream.dataset.seed=0 \
  multistream.training.seed=0
WPT="$OUT_ROOT/pt/whar_tinyhar_senaug/best_joint_model.pt"
[[ -f "$WPT" ]] || { echo "missing $WPT" >&2; exit 1; }
ft_from whar full "$WPT" "$WHAR_CFG"

run_one "pt/shoaib_tinyhar_senaug" "$SH_CFG" "$AUG" \
  multistream.dataset.mode=sim_only \
  multistream.dataset.sim_max_train="$CAP" \
  multistream.dataset.sim_root="$PPDA" \
  multistream.dataset.sim_root_hml="$HML" \
  multistream.dataset.seed=0 \
  multistream.training.seed=0
SPT="$OUT_ROOT/pt/shoaib_tinyhar_senaug/best_joint_model.pt"
[[ -f "$SPT" ]] || { echo "missing $SPT" >&2; exit 1; }
ft_from shoaib 10 "$SPT" "$SH_CFG"
ft_from shoaib 20 "$SPT" "$SH_CFG"

echo "[done] OUT_ROOT=$OUT_ROOT"
python - <<PY
import json, math
from pathlib import Path
root = Path("$OUT_ROOT")
for rel in [
    "pt/whar_tinyhar_senaug",
    "ft/whar_tinyhar_kfull_vanilla_senaug",
    "pt/shoaib_tinyhar_senaug",
    "ft/shoaib_tinyhar_k10_vanilla_senaug",
    "ft/shoaib_tinyhar_k20_vanilla_senaug",
]:
    m = json.loads((root/rel/"metadata.json").read_text())
    f1 = float(m["metrics"]["f1_macro"])
    assert math.isfinite(f1)
    sc = m["resolved_config"]["multistream"]
    ds = sc["dataset"]
    ok = "paper/ppda" in ds["sim_root"] and "paper/hml" in ds.get("sim_root_hml","")
    print(f"{rel} f1={f1:.4f} model={sc['scratch']['model']} mode={ds['mode']} paper_roots={ok}")
PY
