#!/bin/bash
# Opportunity resnet1d real_only, seeds 0/1/2, k=1,2,5,10,20,full.
# Same protocol as run_resnet1d_realonly.sbatch. No sim pretrain.
#SBATCH --job-name=opt_opp_rn_ro
#SBATCH --account=bijv-dtai-gh
#SBATCH --partition=ghx4
#SBATCH --time=04:00:00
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
BASE="${BASE:-/work/nvme/besp/miralemzhang/ptft_paper_out}"
OUT_ROOT="${OUT_ROOT:-$BASE/opp_resnet/ro}"
SCRATCH="$PKG_DIR/configs/scratch/resnet1d.yaml"
DS_CFG="$REPO_ROOT/ts_ssl/config/datasets/opp_g.yaml"
PLAIN="ts_ssl.eval.multistream_datasets:build_multistream_loaders"
# Roots are unused in real_only. Set to the official pools so a leaked sim_only
# would not silently train on the paper pool.
PPDA="${PPDA:-/projects/besp/miralemzhang/UniMTS_22lk/ppdaplus_22lk_v2}"
HML="${HML:-/work/nvme/besp/miralemzhang/hml3d_data_hml22_labeled}"

mkdir -p "$OUT_ROOT" "$BASE/logs"
cd "$REPO_ROOT"
if command -v module >/dev/null 2>&1; then
  module load "${ENV_MODULE:-python/miniforge3_pytorch/2.12.0}"
fi
export PYTHONPATH="$REPO_ROOT:$PKG_DIR:$HOME/.local/lib/python3.12/site-packages:${PYTHONPATH:-}"
unset PTFT_BACKBONE_LR || true
unset PTFT_MASK_CLASSES || true
[[ -f "$SCRATCH" && -f "$DS_CFG" ]] || { echo "missing cfg" >&2; exit 1; }

run_one() {
  local tag="$1"
  shift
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
    --config "$DS_CFG" \
    --config "$SCRATCH" \
    --dataset-factory "$PLAIN" \
    --output-dir "$out" \
    "$@"
}

echo "[opt] opp resnet real_only seeds=0,1,2"
python - <<'PY'
import torch
from torch import nn
from ts_ssl_scratch import build_scratch_encoder
params = {"base_channels": 64, "layers": [2, 2, 2], "emb_dim": 256, "dropout": 0.5, "num_groups": 8}
m = build_scratch_encoder("resnet1d", 15, 200, params)
z = m(torch.randn(2, 15, 200))
assert z.shape == (2, 256)
assert sum(isinstance(x, nn.BatchNorm1d) for x in m.modules()) == 0
print("[opt] resnet1d preflight ok", "gpu", torch.cuda.is_available())
PY

for k in 1 2 5 10 20 full; do
  if [[ "$k" == "full" ]]; then
    karg="multistream.dataset.real_frac=1.0"
  else
    karg="multistream.dataset.real_shots=$k"
  fi
  for s in 0 1 2; do
    run_one "ro_opp_g_resnet1d_k${k}_s${s}" \
      multistream.dataset.mode=real_only \
      $karg \
      multistream.dataset.seed="$s" \
      multistream.training.seed="$s" \
      multistream.dataset.sim_root="$PPDA" \
      multistream.dataset.sim_root_hml="$HML"
  done
done

python - "$OUT_ROOT" <<'PY'
import json, math, sys
from pathlib import Path
root = Path(sys.argv[1])
n = 0
for k in ("1", "2", "5", "10", "20", "full"):
    for s in (0, 1, 2):
        rel = f"ro_opp_g_resnet1d_k{k}_s{s}"
        m = json.loads((root/rel/"metadata.json").read_text())
        sc = m["resolved_config"]["multistream"]
        ds, scratch, tr = sc["dataset"], sc["scratch"], sc["training"]
        f1 = float(m["metrics"]["f1_macro"])
        assert math.isfinite(f1), rel
        assert ds["name"] == "Opp_g" and ds["mode"] == "real_only", rel
        assert scratch["model"] == "resnet1d", rel
        assert not scratch.get("init_from"), rel
        assert ds["seed"] == s and tr["seed"] == s, rel
        assert tr["lr"] == 0.001 and tr["class_balanced_loss"] is True
        assert tr["early_stopping"]["min_epochs"] == 50
        if k == "full":
            assert float(ds["real_frac"]) == 1.0
        else:
            assert int(ds["real_shots"]) == int(k)
        n += 1
        print(f"OK {rel} f1={f1:.4f}")
assert n == 18
print("[done] opp resnet real_only tasks=18")
PY
