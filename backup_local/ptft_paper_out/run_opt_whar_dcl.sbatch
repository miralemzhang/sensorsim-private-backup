#!/bin/bash
# w-HAR DeepConvLSTM, paper pool.
# 1x senaug PT + vanilla full-ft at k=1,2,5,10,20,full.
# Does not overwrite ptft_paper_out/{pt,ft}.
#SBATCH --job-name=opt_whar_dcl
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
OUT_ROOT="${OUT_ROOT:-$BASE/opt_senaug}"
PPDA="${PPDA:-/work/hdd/besp/miralemzhang/joint_pool_auto/paper/ppda}"
HML="${HML:-/work/hdd/besp/miralemzhang/joint_pool_auto/paper/hml}"
CAP="${CAP:-26464}"
PLAIN="ts_ssl.eval.multistream_datasets:build_multistream_loaders"
AUG="ts_ssl_scratch.sim_sensor_aug:build_sim_aug_loaders"
SCRATCH="$PKG_DIR/configs/scratch/deepconvlstm.yaml"
DS_CFG="$PKG_DIR/configs/datasets/whar.yaml"

mkdir -p "$OUT_ROOT" "$BASE/logs"
cd "$REPO_ROOT"
if command -v module >/dev/null 2>&1; then
  module load "${ENV_MODULE:-python/miniforge3_pytorch/2.12.0}"
fi
export PYTHONPATH="$REPO_ROOT:$PKG_DIR:$HOME/.local/lib/python3.12/site-packages:${PYTHONPATH:-}"
unset PTFT_BACKBONE_LR || true
unset PTFT_MASK_CLASSES || true

[[ -f "$DS_CFG" && -f "$SCRATCH" ]] || { echo "missing cfg" >&2; exit 1; }
[[ -d "$PPDA/sim" && -f "$PPDA/manifest.json" ]] || { echo "bad paper PPDA" >&2; exit 1; }
[[ -d "$HML/sim" && -f "$HML/manifest.json" ]] || { echo "bad paper HML" >&2; exit 1; }

run_one() {
  local tag="$1" factory="$2"
  shift 2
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
    --dataset-factory "$factory" \
    --output-dir "$out" \
    "$@"
}

echo "[opt] whar dcl senaug cap=$CAP"
python - <<'PY'
import torch
print("[opt] gpu", torch.cuda.is_available(), torch.cuda.get_device_name(0) if torch.cuda.is_available() else None)
PY

run_one "pt/whar_deepconvlstm_senaug" "$AUG" \
  multistream.dataset.mode=sim_only \
  multistream.dataset.sim_max_train="$CAP" \
  multistream.dataset.sim_root="$PPDA" \
  multistream.dataset.sim_root_hml="$HML" \
  multistream.dataset.seed=0 \
  multistream.training.seed=0
PT="$OUT_ROOT/pt/whar_deepconvlstm_senaug/best_joint_model.pt"
[[ -f "$PT" ]] || { echo "missing $PT" >&2; exit 1; }

for k in 1 2 5 10 20 full; do
  unset PTFT_BACKBONE_LR || true
  unset PTFT_MASK_CLASSES || true
  if [[ "$k" == "full" ]]; then
    KARG="multistream.dataset.real_frac=1.0"
  else
    KARG="multistream.dataset.real_shots=$k"
  fi
  run_one "ft/whar_deepconvlstm_k${k}_vanilla_senaug" "$PLAIN" \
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

python - "$OUT_ROOT" "$PT" <<'PY'
import json, math, sys
from pathlib import Path
root = Path(sys.argv[1]); pt = sys.argv[2]
expect = [("pt/whar_deepconvlstm_senaug", "sim_only", None)]
for k in ("1", "2", "5", "10", "20", "full"):
    expect.append((f"ft/whar_deepconvlstm_k{k}_vanilla_senaug", "real_only", k))
for rel, mode, k in expect:
    m = json.loads((root/rel/"metadata.json").read_text())
    sc = m["resolved_config"]["multistream"]
    ds, scratch = sc["dataset"], sc["scratch"]
    f1 = float(m["metrics"]["f1_macro"])
    assert math.isfinite(f1), rel
    assert scratch["model"] == "deepconvlstm", rel
    assert ds["mode"] == mode and ds["name"] == "w-HAR", rel
    assert ds["seed"] == 0 and sc["training"]["seed"] == 0
    assert "paper/ppda" in ds["sim_root"] and "paper/hml" in ds["sim_root_hml"], rel
    fac = sc["dataset_factory"]
    if mode == "sim_only":
        assert fac.endswith("build_sim_aug_loaders"), fac
        assert m["split_sizes"]["train"] == 26464, rel
    else:
        assert fac.endswith("build_multistream_loaders"), fac
        assert scratch.get("reinit_head", True) is True
        assert scratch.get("freeze_backbone") is False
        assert scratch.get("init_from") == pt
        assert "backbone_lr" not in sc["training"]
        if k == "full":
            assert float(ds.get("real_frac")) == 1.0
        else:
            assert int(ds.get("real_shots")) == int(k)
    print(f"OK {rel} f1={f1:.4f}")
print("[done] whar dcl tasks=7")
PY
