#!/bin/bash
# One GPU, serial: cnn1d GroupNorm (num_groups=8) on mhealth + shoaib.
# Two sim engines, same protocol as ptft_fixed26464 (cap=26464, seed=0, full-ft).
#   official 22lk  +  auto paper-only
# Does not retrain BN cnn1d. Resume-safe: skips a tag if metadata.json has f1_macro.
#
# Interactive:  bash run_cnn1d_gn_mhealth_shoaib.sbatch
# Cluster:      sbatch run_cnn1d_gn_mhealth_shoaib.sbatch
#SBATCH --job-name=cnn1d_gn_two
#SBATCH --account=bijv-dtai-gh
#SBATCH --partition=ghx4
#SBATCH --time=02:00:00
#SBATCH --gres=gpu:1
#SBATCH --nodes=1
#SBATCH --ntasks=1
#SBATCH --cpus-per-task=8
#SBATCH --mem=64G
#SBATCH --output=/work/hdd/bgbj/miralemzhang/multistream_logs/ptft_cnn1d_gn/%x_%j.out
set -euo pipefail

REPO_ROOT="${REPO_ROOT:-/projects/besp/miralemzhang/SensorSim-multistream}"
PKG_DIR="${PKG_DIR:-/work/hdd/bgbj/miralemzhang/multistream-scratch}"
SCRATCH_CONFIG="$PKG_DIR/configs/scratch/cnn1d_gn.yaml"
DATASET_FACTORY="ts_ssl.eval.multistream_datasets:build_multistream_loaders"
OUT_ROOT="${OUT_ROOT:-/work/hdd/bgbj/miralemzhang/multistream_scratch_out/ptft_cnn1d_gn}"
CAP="${CAP:-26464}"
KSHOTS="${KSHOTS:-1 2 5 10 20 full}"

OFF_PPDA="${OFF_PPDA:-/projects/besp/miralemzhang/UniMTS_22lk/ppdaplus_22lk_v2}"
OFF_HML="${OFF_HML:-/work/nvme/besp/miralemzhang/hml3d_data_hml22_labeled}"
PAPER_PPDA="${PAPER_PPDA:-/work/hdd/besp/miralemzhang/joint_pool_auto/paper/ppda}"
PAPER_HML="${PAPER_HML:-/work/hdd/besp/miralemzhang/joint_pool_auto/paper/hml}"

mkdir -p "$OUT_ROOT" /work/hdd/bgbj/miralemzhang/multistream_logs/ptft_cnn1d_gn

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

echo "[preflight] cnn1d_gn num_groups=8  cap=$CAP"
python - <<'PY'
from ts_ssl_scratch import build_scratch_encoder
m = build_scratch_encoder("cnn1d_gn", 9, 200, {"widths": [64, 128, 128], "num_groups": 8})
import torch
from torch import nn
n_gn = sum(isinstance(x, nn.GroupNorm) for x in m.features)
n_bn = sum(isinstance(x, nn.BatchNorm1d) for x in m.features)
z = m(torch.randn(4, 9, 200))
assert z.shape == (4, 128), z.shape
assert n_gn == 3 and n_bn == 0, (n_gn, n_bn)
print("encoder ok  out_dim", m.out_dim, "GroupNorm blocks", n_gn)
PY

for eng in official paper; do
  if [[ "$eng" == "official" ]]; then
    PPDA="$OFF_PPDA"; HML="$OFF_HML"
  else
    PPDA="$PAPER_PPDA"; HML="$PAPER_HML"
  fi
  [[ -d "$PPDA/sim" && -f "$PPDA/manifest.json" ]] || { echo "bad PPDA $PPDA" >&2; exit 1; }
  [[ -d "$HML/sim"  && -f "$HML/manifest.json"  ]] || { echo "bad HML $HML" >&2; exit 1; }

  for ds in mhealth shoaib; do
    CFG="$(cfg_for "$ds")"
    pt_tag="${eng}/pt_${ds}_cnn1d_gn_rfix"
    run_one "$pt_tag" "$CFG" \
      multistream.dataset.mode=sim_only \
      multistream.dataset.sim_max_train="$CAP" \
      multistream.dataset.sim_root="$PPDA" \
      multistream.dataset.sim_root_hml="$HML" \
      multistream.dataset.seed=0 \
      multistream.training.seed=0
    pt_ckpt="$OUT_ROOT/$pt_tag/best_joint_model.pt"
    [[ -f "$pt_ckpt" ]] || { echo "missing PT ckpt $pt_ckpt" >&2; exit 1; }

    for k in $KSHOTS; do
      if [[ "$k" == "full" ]]; then
        karg="multistream.dataset.real_frac=1.0"
      else
        karg="multistream.dataset.real_shots=$k"
      fi
      ft_tag="${eng}/ft_${ds}_cnn1d_gn_rfix_k${k}_fullft_s0"
      # shellcheck disable=SC2086
      run_one "$ft_tag" "$CFG" \
        multistream.dataset.mode=real_only \
        $karg \
        "multistream.scratch.init_from=$pt_ckpt" \
        multistream.scratch.freeze_backbone=false \
        multistream.dataset.seed=0 \
        multistream.training.seed=0
    done
  done
done

echo "[done] OUT_ROOT=$OUT_ROOT"
