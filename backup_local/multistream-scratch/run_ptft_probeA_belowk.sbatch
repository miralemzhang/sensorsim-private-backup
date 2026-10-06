#!/bin/bash
# Official-pool probe A fill-in: keep-head / disc-LR / both, only at k where
# vanilla PT→FT f1_macro < real-only 3-seed mean. Does not touch job 3153909
# or ptft_probe18/. Reuses ptft_fixed26464 vanilla PT. Seed 0, full-ft.
# No paper-only: that would require retraining paper vanilla PT.
#
# Included (blue < black, not already in 3153909 official A):
#   w-HAR transformer k=5, k=20
#   har70plus transformer k=1, k=full
# Skipped:
#   RealWorld attend: only full was below; that cell is already in 3153909
#   w-HAR k=1 and har70plus k=20: already in 3153909
#   all k where vanilla >= real-only mean
#
# Cluster: sbatch run_ptft_probeA_belowk.sbatch
#SBATCH --job-name=ptft_kfill
#SBATCH --account=bijv-dtai-gh
#SBATCH --partition=ghx4
#SBATCH --time=03:00:00
#SBATCH --gres=gpu:1
#SBATCH --nodes=1
#SBATCH --ntasks=1
#SBATCH --cpus-per-task=8
#SBATCH --mem=64G
#SBATCH --output=/work/hdd/bgbj/miralemzhang/multistream_logs/ptft_kfill/%x_%j.out
set -euo pipefail

REPO_ROOT="${REPO_ROOT:-/projects/besp/miralemzhang/SensorSim-multistream}"
PKG_DIR="${PKG_DIR:-/work/hdd/bgbj/miralemzhang/multistream-scratch}"
BASE_PT="${BASE_PT:-/work/hdd/bgbj/miralemzhang/multistream_scratch_out/ptft_fixed26464}"
OUT_ROOT="${OUT_ROOT:-/work/hdd/bgbj/miralemzhang/multistream_scratch_out/ptft_kfill}"
PPDA="${PPDA:-/projects/besp/miralemzhang/UniMTS_22lk/ppdaplus_22lk_v2}"
HML="${HML:-/work/nvme/besp/miralemzhang/hml3d_data_hml22_labeled}"
BB_LR="${BB_LR:-1.0e-5}"
DATASET_FACTORY_PLAIN="ts_ssl.eval.multistream_datasets:build_multistream_loaders"

mkdir -p "$OUT_ROOT" /work/hdd/bgbj/miralemzhang/multistream_logs/ptft_kfill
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

echo "[preflight] kfill backbone_lr=$BB_LR OUT_ROOT=$OUT_ROOT"
python - <<'PY'
import os, torch
os.environ["PTFT_BACKBONE_LR"] = "1e-5"
from ts_ssl_scratch.probe_hooks import install_from_env
from ts_ssl_scratch.classifier import EarlyFusionScratchClassifier
from ts_ssl_scratch.registry import build_scratch_encoder
install_from_env()
enc = build_scratch_encoder("transformer", 6, 200, {
    "d_model": 128, "patch_len": 10, "nhead": 4, "num_layers": 4,
    "dim_feedforward": 256, "dropout": 0.1,
})
model = EarlyFusionScratchClassifier(enc, ("a", "b"), 3)
x = torch.zeros(2, 2, 3, 200)
model.initialize_head(x)
opt = torch.optim.AdamW(model.parameters(), lr=1e-3)
lrs = sorted({float(g["lr"]) for g in opt.param_groups})
assert 1e-5 in lrs and 1e-3 in lrs, lrs
print("hook ok param_group_lrs", lrs)
PY
unset PTFT_BACKBONE_LR || true

[[ -d "$PPDA/sim" && -f "$PPDA/manifest.json" ]] || { echo "bad PPDA $PPDA" >&2; exit 1; }
[[ -d "$HML/sim" && -f "$HML/manifest.json" ]] || { echo "bad HML $HML" >&2; exit 1; }

A_CELLS=(
  "whar transformer 5"
  "whar transformer 20"
  "har70plus transformer 1"
  "har70plus transformer full"
)

echo "[A official kfill] keephead / disclr / keephead_disclr"
for cell in "${A_CELLS[@]}"; do
  set -- $cell
  ds="$1" model="$2" k="$3"
  CFG="$(cfg_for "$ds")"
  SCRATCH="$PKG_DIR/configs/scratch/${model}.yaml"
  PT_CKPT="$BASE_PT/pt_${ds}_${model}_rfix/best_joint_model.pt"
  [[ -f "$PT_CKPT" ]] || { echo "missing official PT $PT_CKPT" >&2; exit 1; }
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
  run_one "official/A/ft_${ds}_${model}_k${k}_keephead_s0" "$CFG" "$SCRATCH" "$DATASET_FACTORY_PLAIN" \
    "${COMMON[@]}" \
    multistream.scratch.reinit_head=false

  export PTFT_BACKBONE_LR="$BB_LR"
  run_one "official/A/ft_${ds}_${model}_k${k}_disclr_s0" "$CFG" "$SCRATCH" "$DATASET_FACTORY_PLAIN" \
    "${COMMON[@]}" \
    multistream.scratch.reinit_head=true \
    "multistream.training.backbone_lr=$BB_LR"

  export PTFT_BACKBONE_LR="$BB_LR"
  run_one "official/A/ft_${ds}_${model}_k${k}_keephead_disclr_s0" "$CFG" "$SCRATCH" "$DATASET_FACTORY_PLAIN" \
    "${COMMON[@]}" \
    multistream.scratch.reinit_head=false \
    "multistream.training.backbone_lr=$BB_LR"
  unset PTFT_BACKBONE_LR || true
done

echo "[done] OUT_ROOT=$OUT_ROOT"
python - <<'PY'
import json, os, math
root = os.environ["OUT_ROOT"]
n_ok = 0
for dirpath, _, files in os.walk(root):
    if "metadata.json" not in files:
        continue
    p = os.path.join(dirpath, "metadata.json")
    try:
        v = json.load(open(p)).get("metrics", {}).get("f1_macro")
        ok = v is not None and math.isfinite(float(v))
    except Exception:
        ok = False
        v = None
    tag = os.path.relpath(dirpath, root)
    print(("OK  " if ok else "BAD ") + tag, "" if not ok else f"{float(v):.3f}")
    n_ok += int(ok)
print(f"complete ok={n_ok}")
PY
