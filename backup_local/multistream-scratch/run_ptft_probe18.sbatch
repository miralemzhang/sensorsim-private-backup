#!/bin/bash
# One GPU, serial, seed 0. Additive probes (does not rewrite ptft_fixed26464).
# Two sim pools: official 22lk  +  auto paper-only.
#   A  keep-head / disc-LR / both on 4 red cells
#      official: reuse existing PT; paper: train vanilla PT first
#   B  sim sensor-domain rand PT, then vanilla FT
# Resume-safe: skip a tag if metadata.json has finite f1_macro.
#
# Cluster: sbatch run_ptft_probe18.sbatch
#SBATCH --job-name=ptft_probe18
#SBATCH --account=bijv-dtai-gh
#SBATCH --partition=ghx4
#SBATCH --time=12:00:00
#SBATCH --gres=gpu:1
#SBATCH --nodes=1
#SBATCH --ntasks=1
#SBATCH --cpus-per-task=8
#SBATCH --mem=64G
#SBATCH --output=/work/hdd/bgbj/miralemzhang/multistream_logs/ptft_probe18/%x_%j.out
set -euo pipefail

REPO_ROOT="${REPO_ROOT:-/projects/besp/miralemzhang/SensorSim-multistream}"
PKG_DIR="${PKG_DIR:-/work/hdd/bgbj/miralemzhang/multistream-scratch}"
BASE_PT="${BASE_PT:-/work/hdd/bgbj/miralemzhang/multistream_scratch_out/ptft_fixed26464}"
OUT_ROOT="${OUT_ROOT:-/work/hdd/bgbj/miralemzhang/multistream_scratch_out/ptft_probe18}"
OFF_PPDA="${OFF_PPDA:-/projects/besp/miralemzhang/UniMTS_22lk/ppdaplus_22lk_v2}"
OFF_HML="${OFF_HML:-/work/nvme/besp/miralemzhang/hml3d_data_hml22_labeled}"
PAPER_PPDA="${PAPER_PPDA:-/work/hdd/besp/miralemzhang/joint_pool_auto/paper/ppda}"
PAPER_HML="${PAPER_HML:-/work/hdd/besp/miralemzhang/joint_pool_auto/paper/hml}"
CAP="${CAP:-26464}"
BB_LR="${BB_LR:-1.0e-5}"
DATASET_FACTORY_PLAIN="ts_ssl.eval.multistream_datasets:build_multistream_loaders"
DATASET_FACTORY_AUG="ts_ssl_scratch.sim_sensor_aug:build_sim_aug_loaders"

mkdir -p "$OUT_ROOT" /work/hdd/bgbj/miralemzhang/multistream_logs/ptft_probe18
export OUT_ROOT

if command -v module >/dev/null 2>&1; then
  module load "${ENV_MODULE:-python/miniforge3_pytorch/2.12.0}"
fi
cd "$REPO_ROOT"
export PYTHONPATH="$REPO_ROOT:$PKG_DIR:$HOME/.local/lib/python3.12/site-packages:${PYTHONPATH:-}"
unset PTFT_BACKBONE_LR || true

cfg_for() {
  local ds="$1" cfg
  cfg="$REPO_ROOT/ts_ssl/config/datasets/${ds}.yaml"
  [[ -f "$cfg" ]] || cfg="$PKG_DIR/configs/datasets/${ds}.yaml"
  [[ -f "$cfg" ]] || { echo "missing yaml for $ds" >&2; return 1; }
  echo "$cfg"
}

done_ok() {
  python - "$1" <<'PY'
import json, math, sys
p = sys.argv[1]
try:
    m = json.load(open(p))
    v = m.get("metrics", {}).get("f1_macro")
except Exception:
    sys.exit(1)
if v is None:
    sys.exit(1)
try:
    x = float(v)
except (TypeError, ValueError):
    sys.exit(1)
sys.exit(0 if math.isfinite(x) else 1)
PY
}

run_one() {
  local tag="$1" ds_cfg="$2" scratch_cfg="$3" factory="$4"
  shift 4
  local out="$OUT_ROOT/$tag"
  if done_ok "$out/metadata.json"; then
    echo "[skip] $tag"
    return 0
  fi
  echo "===== $tag  factory=$factory  PTFT_BACKBONE_LR=${PTFT_BACKBONE_LR:-} ====="
  python -m ts_ssl.scripts.run_multistream_full_finetune \
    --config "$REPO_ROOT/ts_ssl/config/multistream_full_finetune.yaml" \
    --config "$ds_cfg" \
    --config "$scratch_cfg" \
    --dataset-factory "$factory" \
    --output-dir "$out" \
    "$@"
}

karg_for() {
  local k="$1"
  if [[ "$k" == "full" ]]; then
    echo "multistream.dataset.real_frac=1.0"
  else
    echo "multistream.dataset.real_shots=$k"
  fi
}

echo "[preflight] probe18 cap=$CAP backbone_lr=$BB_LR"
python - <<'PY'
import os, numpy as np, torch
os.environ["PTFT_BACKBONE_LR"] = "1e-5"
from ts_ssl_scratch.probe_hooks import install_from_env
from ts_ssl_scratch.sim_sensor_aug import augment_sim_train
install_from_env()
x = torch.randn(8, 2, 3, 200)
y = augment_sim_train(x, seed=0)
assert y.shape == x.shape, y.shape
assert torch.isfinite(y).all()
print("aug ok", float((y - x).abs().mean()))
PY
unset PTFT_BACKBONE_LR || true

A_CELLS=(
  "opp_g attend 5"
  "whar transformer 1"
  "har70plus transformer 20"
  "realworld attend full"
)
B_CELLS=(
  "realworld attend full"
  "har70plus transformer 20"
  "whar transformer 1"
)

for eng in official paper; do
  if [[ "$eng" == "official" ]]; then
    PPDA="$OFF_PPDA"; HML="$OFF_HML"
  else
    PPDA="$PAPER_PPDA"; HML="$PAPER_HML"
  fi
  [[ -d "$PPDA/sim" && -f "$PPDA/manifest.json" ]] || { echo "bad PPDA $PPDA" >&2; exit 1; }
  [[ -d "$HML/sim" && -f "$HML/manifest.json" ]] || { echo "bad HML $HML" >&2; exit 1; }

  echo "[A $eng] keephead / disclr / keephead_disclr"
  for cell in "${A_CELLS[@]}"; do
    set -- $cell
    ds="$1" model="$2" k="$3"
    CFG="$(cfg_for "$ds")"
    SCRATCH="$PKG_DIR/configs/scratch/${model}.yaml"
    if [[ "$eng" == "official" ]]; then
      PT_CKPT="$BASE_PT/pt_${ds}_${model}_rfix/best_joint_model.pt"
      [[ -f "$PT_CKPT" ]] || { echo "missing official PT $PT_CKPT" >&2; exit 1; }
    else
      pt_tag="${eng}/A/pt_${ds}_${model}_rfix"
      unset PTFT_BACKBONE_LR || true
      run_one "$pt_tag" "$CFG" "$SCRATCH" "$DATASET_FACTORY_PLAIN" \
        multistream.dataset.mode=sim_only \
        multistream.dataset.sim_max_train="$CAP" \
        multistream.dataset.sim_root="$PPDA" \
        multistream.dataset.sim_root_hml="$HML" \
        multistream.dataset.seed=0 \
        multistream.training.seed=0
      PT_CKPT="$OUT_ROOT/$pt_tag/best_joint_model.pt"
      [[ -f "$PT_CKPT" ]] || { echo "missing paper PT $PT_CKPT" >&2; exit 1; }
    fi
    KARG="$(karg_for "$k")"
    COMMON=(
      multistream.dataset.mode=real_only
      $KARG
      "multistream.scratch.init_from=$PT_CKPT"
      multistream.scratch.freeze_backbone=false
      multistream.dataset.seed=0
      multistream.training.seed=0
      multistream.dataset.sim_root="$PPDA"
      multistream.dataset.sim_root_hml="$HML"
    )

    unset PTFT_BACKBONE_LR || true
    run_one "${eng}/A/ft_${ds}_${model}_k${k}_keephead_s0" "$CFG" "$SCRATCH" "$DATASET_FACTORY_PLAIN" \
      "${COMMON[@]}" \
      multistream.scratch.reinit_head=false

    export PTFT_BACKBONE_LR="$BB_LR"
    run_one "${eng}/A/ft_${ds}_${model}_k${k}_disclr_s0" "$CFG" "$SCRATCH" "$DATASET_FACTORY_PLAIN" \
      "${COMMON[@]}" \
      multistream.scratch.reinit_head=true \
      "multistream.training.backbone_lr=$BB_LR"

    export PTFT_BACKBONE_LR="$BB_LR"
    run_one "${eng}/A/ft_${ds}_${model}_k${k}_keephead_disclr_s0" "$CFG" "$SCRATCH" "$DATASET_FACTORY_PLAIN" \
      "${COMMON[@]}" \
      multistream.scratch.reinit_head=false \
      "multistream.training.backbone_lr=$BB_LR"
    unset PTFT_BACKBONE_LR || true
  done

  echo "[B $eng] aug PT + vanilla FT"
  for cell in "${B_CELLS[@]}"; do
    set -- $cell
    ds="$1" model="$2" k="$3"
    CFG="$(cfg_for "$ds")"
    SCRATCH="$PKG_DIR/configs/scratch/${model}.yaml"
    unset PTFT_BACKBONE_LR || true

    pt_tag="${eng}/B/pt_${ds}_${model}_senaug_rfix"
    run_one "$pt_tag" "$CFG" "$SCRATCH" "$DATASET_FACTORY_AUG" \
      multistream.dataset.mode=sim_only \
      multistream.dataset.sim_max_train="$CAP" \
      multistream.dataset.sim_root="$PPDA" \
      multistream.dataset.sim_root_hml="$HML" \
      multistream.dataset.seed=0 \
      multistream.training.seed=0
    pt_ckpt="$OUT_ROOT/$pt_tag/best_joint_model.pt"
    [[ -f "$pt_ckpt" ]] || { echo "missing aug PT $pt_ckpt" >&2; exit 1; }

    KARG="$(karg_for "$k")"
    run_one "${eng}/B/ft_${ds}_${model}_k${k}_senaug_s0" "$CFG" "$SCRATCH" "$DATASET_FACTORY_PLAIN" \
      multistream.dataset.mode=real_only \
      $KARG \
      "multistream.scratch.init_from=$pt_ckpt" \
      multistream.scratch.freeze_backbone=false \
      multistream.scratch.reinit_head=true \
      multistream.dataset.seed=0 \
      multistream.training.seed=0 \
      multistream.dataset.sim_root="$PPDA" \
      multistream.dataset.sim_root_hml="$HML"
  done
done

echo "[done] OUT_ROOT=$OUT_ROOT"
python - <<'PY'
import json, os, math
root = os.environ.get("OUT_ROOT", "/work/hdd/bgbj/miralemzhang/multistream_scratch_out/ptft_probe18")
n_ok = n_miss = 0
for dirpath, _, files in os.walk(root):
    if "metadata.json" in files:
        p = os.path.join(dirpath, "metadata.json")
        try:
            v = json.load(open(p)).get("metrics", {}).get("f1_macro")
            ok = v is not None and math.isfinite(float(v))
        except Exception:
            ok = False
        tag = os.path.relpath(dirpath, root)
        print(("OK  " if ok else "BAD ") + tag, "" if not ok else f"{float(v):.3f}")
        n_ok += int(ok); n_miss += int(not ok)
print(f"complete ok={n_ok}")
PY
