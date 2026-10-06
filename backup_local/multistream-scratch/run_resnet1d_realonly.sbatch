#!/bin/bash
# Matched real_only baselines for resnet1d on har70plus and shoaib.
# Same k-shot protocol as submit_pretrain_ft.sh RO: no init_from, seeds 0/1/2.
# Seed 0 shares the k-shot draw with ptft_resnet1d official FT (seed 0).
#
# Cluster: sbatch run_resnet1d_realonly.sbatch
#SBATCH --job-name=resnet1d_ro
#SBATCH --account=bijv-dtai-gh
#SBATCH --partition=ghx4
#SBATCH --time=02:00:00
#SBATCH --gres=gpu:1
#SBATCH --nodes=1
#SBATCH --ntasks=1
#SBATCH --cpus-per-task=8
#SBATCH --mem=64G
#SBATCH --output=/work/hdd/bgbj/miralemzhang/multistream_logs/ptft_resnet1d/%x_%j.out
set -euo pipefail

REPO_ROOT="${REPO_ROOT:-/projects/besp/miralemzhang/SensorSim-multistream}"
PKG_DIR="${PKG_DIR:-/work/hdd/bgbj/miralemzhang/multistream-scratch}"
SCRATCH_CONFIG="$PKG_DIR/configs/scratch/resnet1d.yaml"
DATASET_FACTORY="ts_ssl.eval.multistream_datasets:build_multistream_loaders"
OUT_ROOT="${OUT_ROOT:-/work/hdd/bgbj/miralemzhang/multistream_scratch_out/ptft_resnet1d}"
KSHOTS="${KSHOTS:-1 2 5 10 20 full}"
SEEDS="${SEEDS:-0 1 2}"
DATASETS="${DATASETS:-har70plus shoaib}"
PPDA="${PPDA:-/projects/besp/miralemzhang/UniMTS_22lk/ppdaplus_22lk_v2}"
HML="${HML:-/work/nvme/besp/miralemzhang/hml3d_data_hml22_labeled}"

mkdir -p "$OUT_ROOT" /work/hdd/bgbj/miralemzhang/multistream_logs/ptft_resnet1d
export OUT_ROOT

if command -v module >/dev/null 2>&1; then
  module load "${ENV_MODULE:-python/miniforge3_pytorch/2.12.0}"
fi
cd "$REPO_ROOT"
export PYTHONPATH="$REPO_ROOT:$PKG_DIR:$HOME/.local/lib/python3.12/site-packages:${PYTHONPATH:-}"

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
    v = json.load(open(p)).get("metrics", {}).get("f1_macro")
    x = float(v)
except Exception:
    sys.exit(1)
sys.exit(0 if math.isfinite(x) else 1)
PY
}

run_one() {
  local tag="$1" ds_cfg="$2"
  shift 2
  local out="$OUT_ROOT/$tag"
  if done_ok "$out/metadata.json"; then
    echo "[skip] $tag"
    return 0
  fi
  echo "===== $tag ====="
  python -m ts_ssl.scripts.run_multistream_full_finetune \
    --config "$REPO_ROOT/ts_ssl/config/multistream_full_finetune.yaml" \
    --config "$ds_cfg" \
    --config "$SCRATCH_CONFIG" \
    --dataset-factory "$DATASET_FACTORY" \
    --output-dir "$out" \
    "$@"
}

echo "[preflight] resnet1d real_only datasets=$DATASETS k=$KSHOTS seeds=$SEEDS"
python - <<'PY'
import torch
from torch import nn
from ts_ssl_scratch import build_scratch_encoder, EarlyFusionScratchClassifier

params = {"base_channels": 64, "layers": [2, 2, 2], "emb_dim": 256, "dropout": 0.5, "num_groups": 8}
for cin, streams in [(6, ("back", "thigh")), (15, ("a", "b", "c", "d", "e"))]:
    m = build_scratch_encoder("resnet1d", cin, 200, params)
    n_gn = sum(isinstance(x, nn.GroupNorm) for x in m.modules())
    n_bn = sum(isinstance(x, nn.BatchNorm1d) for x in m.modules())
    z = m(torch.randn(4, cin, 200))
    assert z.shape == (4, 256), z.shape
    assert n_bn == 0 and n_gn >= 15, (n_gn, n_bn)
    print("ok Cin", cin, "GN", n_gn)
print("resnet1d real_only preflight ok")
PY

[[ -f "$SCRATCH_CONFIG" ]] || { echo "missing $SCRATCH_CONFIG" >&2; exit 1; }

for ds in $DATASETS; do
  CFG="$(cfg_for "$ds")"
  for k in $KSHOTS; do
    if [[ "$k" == "full" ]]; then
      karg="multistream.dataset.real_frac=1.0"
    else
      karg="multistream.dataset.real_shots=$k"
    fi
    for s in $SEEDS; do
      run_one "official/ro_${ds}_resnet1d_k${k}_s${s}" "$CFG" \
        multistream.dataset.mode=real_only \
        $karg \
        multistream.dataset.seed="$s" \
        multistream.training.seed="$s" \
        multistream.dataset.sim_root="$PPDA" \
        multistream.dataset.sim_root_hml="$HML"
    done
  done
done

echo "[done] OUT_ROOT=$OUT_ROOT"
python - <<'PY'
import json, os, math
root = os.environ["OUT_ROOT"]
n_ok = 0
for dp, _, fs in os.walk(root):
    if "metadata.json" not in fs:
        continue
    if "/ro_" not in dp.replace("\\", "/"):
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
