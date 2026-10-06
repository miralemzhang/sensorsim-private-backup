#!/bin/bash
# Official-pool disc-LR full-ft for har70plus × deepconvlstm at k=1/2/5.
# Reuses ptft_fixed26464 vanilla PT. reinit_head=true (vanilla except backbone 1e-5).
# Does not change DeepConvLSTMEncoder. No stratified PT (would feed stairs
# into a test set with 0-support stairs).
#
# Cluster: sbatch run_har70plus_dcl_disclr.sbatch
# Do not submit until smoke is signed off.
#SBATCH --job-name=h70_dcl_lr
#SBATCH --account=bijv-dtai-gh
#SBATCH --partition=ghx4
#SBATCH --time=02:00:00
#SBATCH --gres=gpu:1
#SBATCH --nodes=1
#SBATCH --ntasks=1
#SBATCH --cpus-per-task=8
#SBATCH --mem=64G
#SBATCH --output=/work/hdd/bgbj/miralemzhang/multistream_logs/ptft_har70_dcl_disclr/%x_%j.out
set -euo pipefail

REPO_ROOT="${REPO_ROOT:-/projects/besp/miralemzhang/SensorSim-multistream}"
PKG_DIR="${PKG_DIR:-/work/hdd/bgbj/miralemzhang/multistream-scratch}"
BASE_PT="${BASE_PT:-/work/hdd/bgbj/miralemzhang/multistream_scratch_out/ptft_fixed26464}"
OUT_ROOT="${OUT_ROOT:-/work/hdd/bgbj/miralemzhang/multistream_scratch_out/ptft_har70_dcl_disclr}"
PPDA="${PPDA:-/projects/besp/miralemzhang/UniMTS_22lk/ppdaplus_22lk_v2}"
HML="${HML:-/work/nvme/besp/miralemzhang/hml3d_data_hml22_labeled}"
BB_LR="${BB_LR:-1.0e-5}"
DATASET_FACTORY="ts_ssl.eval.multistream_datasets:build_multistream_loaders"
KSHOTS="${KSHOTS:-1 2 5}"

mkdir -p "$OUT_ROOT" /work/hdd/bgbj/miralemzhang/multistream_logs/ptft_har70_dcl_disclr
export OUT_ROOT

if command -v module >/dev/null 2>&1; then
  module load "${ENV_MODULE:-python/miniforge3_pytorch/2.12.0}"
fi
cd "$REPO_ROOT"
export PYTHONPATH="$REPO_ROOT:$PKG_DIR:$HOME/.local/lib/python3.12/site-packages:${PYTHONPATH:-}"

CFG="$REPO_ROOT/ts_ssl/config/datasets/har70plus.yaml"
SCRATCH="$PKG_DIR/configs/scratch/deepconvlstm.yaml"
PT_CKPT="$BASE_PT/pt_har70plus_deepconvlstm_rfix/best_joint_model.pt"
[[ -f "$CFG" ]] || { echo "missing $CFG" >&2; exit 1; }
[[ -f "$SCRATCH" ]] || { echo "missing $SCRATCH" >&2; exit 1; }
[[ -f "$PT_CKPT" ]] || { echo "missing PT $PT_CKPT" >&2; exit 1; }

done_ok() {
  python - "$1" <<'PY'
import json, math, sys
p = sys.argv[1]
try:
    v = json.load(open(p)).get("metrics", {}).get("f1_macro")
    x = float(v)
except Exception:
    sys.exit(1)
sys.exit(0 if math.isfinite(x) else 1)
PY
}

run_one() {
  local tag="$1"
  shift
  local out="$OUT_ROOT/$tag"
  if done_ok "$out/metadata.json"; then
    echo "[skip] $tag"
    return 0
  fi
  echo "===== $tag  PTFT_BACKBONE_LR=${PTFT_BACKBONE_LR:-} ====="
  python -m ts_ssl.scripts.run_multistream_full_finetune \
    --config "$REPO_ROOT/ts_ssl/config/multistream_full_finetune.yaml" \
    --config "$CFG" \
    --config "$SCRATCH" \
    --dataset-factory "$DATASET_FACTORY" \
    --output-dir "$out" \
    "$@"
}

echo "[preflight] har70plus dcl disc-LR backbone=$BB_LR"
python - <<'PY'
import os, torch
os.environ["PTFT_BACKBONE_LR"] = "1e-5"
from ts_ssl_scratch.probe_hooks import install_from_env
from ts_ssl_scratch.classifier import EarlyFusionScratchClassifier
from ts_ssl_scratch.registry import build_scratch_encoder
install_from_env()
enc = build_scratch_encoder("deepconvlstm", 6, 200, {
    "num_filters": 64, "filter_size": 5, "num_conv_layers": 4,
    "lstm_hidden": 128, "num_lstm_layers": 2, "dropout": 0.5,
})
model = EarlyFusionScratchClassifier(
    enc, ("back", "thigh"), 7, expected_channels=3, expected_samples=200,
)
x = torch.zeros(2, 2, 3, 200)
model.initialize_head(x)
opt = torch.optim.AdamW(model.parameters(), lr=1e-3)
lrs = sorted({float(g["lr"]) for g in opt.param_groups})
assert 1e-5 in lrs and 1e-3 in lrs, lrs
print("hook ok param_group_lrs", lrs)
PY

[[ -d "$PPDA/sim" && -f "$PPDA/manifest.json" ]] || { echo "bad PPDA $PPDA" >&2; exit 1; }
[[ -d "$HML/sim" && -f "$HML/manifest.json" ]] || { echo "bad HML $HML" >&2; exit 1; }

export PTFT_BACKBONE_LR="$BB_LR"
for k in $KSHOTS; do
  if [[ "$k" == "full" ]]; then
    karg="multistream.dataset.real_frac=1.0"
  else
    karg="multistream.dataset.real_shots=$k"
  fi
  run_one "official/ft_har70plus_deepconvlstm_k${k}_disclr_s0" \
    multistream.dataset.mode=real_only \
    $karg \
    "multistream.scratch.init_from=$PT_CKPT" \
    multistream.scratch.freeze_backbone=false \
    multistream.scratch.reinit_head=true \
    "multistream.training.backbone_lr=$BB_LR" \
    multistream.dataset.seed=0 \
    multistream.training.seed=0 \
    multistream.dataset.sim_root="$PPDA" \
    multistream.dataset.sim_root_hml="$HML"
done
unset PTFT_BACKBONE_LR || true

echo "[done] OUT_ROOT=$OUT_ROOT"
python - <<'PY'
import json, os, math
root = os.environ["OUT_ROOT"]
n_ok = 0
for dp, _, fs in os.walk(root):
    if "metadata.json" not in fs:
        continue
    p = os.path.join(dp, "metadata.json")
    try:
        v = json.load(open(p)).get("metrics", {}).get("f1_macro")
        ok = v is not None and math.isfinite(float(v))
    except Exception:
        ok = False
    print(("OK  " if ok else "BAD ") + os.path.relpath(dp, root),
          "" if not ok else f"{float(v):.3f}")
    n_ok += int(ok)
print(f"complete ok={n_ok}")
PY
