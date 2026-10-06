#!/bin/bash
# Opportunity resnet1d vanilla PT + k-shot full-ft, seed 0.
# Arg: official | paper
#   official: blue line, official PPDA+HML
#   paper:    orange line, paper-only pools (both roots required)
#SBATCH --job-name=opt_opp_rn
#SBATCH --account=bijv-dtai-gh
#SBATCH --partition=ghx4
#SBATCH --time=08:00:00
#SBATCH --gres=gpu:1
#SBATCH --nodes=1
#SBATCH --ntasks=1
#SBATCH --cpus-per-task=8
#SBATCH --mem=64G
#SBATCH --output=/work/nvme/besp/miralemzhang/ptft_paper_out/logs/%x_%j.out
set -euo pipefail
unset PTFT_BACKBONE_LR || true
unset PTFT_MASK_CLASSES || true

POOL="${1:?official|paper}"
REPO_ROOT="${REPO_ROOT:-/projects/besp/miralemzhang/SensorSim-multistream}"
PKG_DIR="${PKG_DIR:-/work/hdd/bgbj/miralemzhang/multistream-scratch}"
BASE="${BASE:-/work/nvme/besp/miralemzhang/ptft_paper_out}"
SCRATCH="$PKG_DIR/configs/scratch/resnet1d.yaml"
DS_CFG="$REPO_ROOT/ts_ssl/config/datasets/opp_g.yaml"
PLAIN="ts_ssl.eval.multistream_datasets:build_multistream_loaders"
CAP="${CAP:-26464}"

case "$POOL" in
  official)
    OUT_ROOT="$BASE/opp_resnet/official"
    PPDA="${PPDA:-/projects/besp/miralemzhang/UniMTS_22lk/ppdaplus_22lk_v2}"
    HML="${HML:-/work/nvme/besp/miralemzhang/hml3d_data_hml22_labeled}"
    PT_TAG="pt_opp_g_resnet1d_rfix"
    FT_FMT="ft_opp_g_resnet1d_rfix_k%s_fullft_s0"
    ROOT_NEEDLE_PPDA="ppdaplus_22lk_v2"
    ROOT_NEEDLE_HML="hml3d_data_hml22_labeled"
    ;;
  paper)
    OUT_ROOT="$BASE/opp_resnet/paper"
    PPDA="${PPDA:-/work/hdd/besp/miralemzhang/joint_pool_auto/paper/ppda}"
    HML="${HML:-/work/hdd/besp/miralemzhang/joint_pool_auto/paper/hml}"
    PT_TAG="pt_opp_g_resnet1d_vanilla"
    FT_FMT="ft_opp_g_resnet1d_k%s_vanilla"
    ROOT_NEEDLE_PPDA="paper/ppda"
    ROOT_NEEDLE_HML="paper/hml"
    ;;
  *)
    echo "pool must be official or paper, got $POOL" >&2
    exit 1
    ;;
esac

mkdir -p "$OUT_ROOT" "$BASE/logs"
cd "$REPO_ROOT"
if command -v module >/dev/null 2>&1; then
  module load "${ENV_MODULE:-python/miniforge3_pytorch/2.12.0}"
fi
export PYTHONPATH="$REPO_ROOT:$PKG_DIR:$HOME/.local/lib/python3.12/site-packages:${PYTHONPATH:-}"
export OUT_ROOT PT_TAG FT_FMT ROOT_NEEDLE_PPDA ROOT_NEEDLE_HML
unset PTFT_BACKBONE_LR || true
unset PTFT_MASK_CLASSES || true

[[ -f "$SCRATCH" && -f "$DS_CFG" ]] || { echo "missing cfg" >&2; exit 1; }
[[ -d "$PPDA/sim" && -f "$PPDA/manifest.json" ]] || { echo "bad PPDA $PPDA" >&2; exit 1; }
[[ -d "$HML/sim" && -f "$HML/manifest.json" ]] || { echo "bad HML $HML" >&2; exit 1; }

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

echo "[opt] opp resnet pool=$POOL cap=$CAP"
echo "[opt] PPDA=$PPDA"
echo "[opt] HML=$HML"
python - <<'PY'
import torch
print("[opt] gpu", torch.cuda.is_available(), torch.cuda.get_device_name(0) if torch.cuda.is_available() else None)
PY

run_one "$PT_TAG" \
  multistream.dataset.mode=sim_only \
  multistream.dataset.sim_max_train="$CAP" \
  multistream.dataset.sim_root="$PPDA" \
  multistream.dataset.sim_root_hml="$HML" \
  multistream.dataset.seed=0 \
  multistream.training.seed=0
PT="$OUT_ROOT/$PT_TAG/best_joint_model.pt"
[[ -f "$PT" ]] || { echo "missing $PT" >&2; exit 1; }

for k in 1 2 5 10 20 full; do
  if [[ "$k" == "full" ]]; then
    karg="multistream.dataset.real_frac=1.0"
  else
    karg="multistream.dataset.real_shots=$k"
  fi
  # shellcheck disable=SC2059
  tag="$(printf "$FT_FMT" "$k")"
  run_one "$tag" \
    multistream.dataset.mode=real_only \
    $karg \
    "multistream.scratch.init_from=$PT" \
    multistream.scratch.freeze_backbone=false \
    multistream.scratch.reinit_head=true \
    multistream.dataset.seed=0 \
    multistream.training.seed=0 \
    multistream.dataset.sim_root="$PPDA" \
    multistream.dataset.sim_root_hml="$HML"
done

python - "$OUT_ROOT" "$PT" <<'PY'
import json, math, os, sys
from pathlib import Path
root = Path(sys.argv[1]); pt = sys.argv[2]
pt_tag = os.environ["PT_TAG"]
fmt = os.environ["FT_FMT"]
need_p = os.environ["ROOT_NEEDLE_PPDA"]
need_h = os.environ["ROOT_NEEDLE_HML"]
rels = [pt_tag] + [fmt % k for k in ("1", "2", "5", "10", "20", "full")]
assert len(rels) == 7
for rel in rels:
    m = json.loads((root/rel/"metadata.json").read_text())
    sc = m["resolved_config"]["multistream"]
    ds, scratch, tr = sc["dataset"], sc["scratch"], sc["training"]
    f1 = float(m["metrics"]["f1_macro"])
    assert math.isfinite(f1), rel
    assert ds["name"] == "Opp_g" and scratch["model"] == "resnet1d", rel
    assert ds["seed"] == 0 and tr["seed"] == 0
    assert tr["lr"] == 0.001 and tr["weight_decay"] == 0.0001
    assert tr["class_balanced_loss"] is True
    assert need_p in ds["sim_root"] and need_h in ds["sim_root_hml"], (rel, ds["sim_root"], ds.get("sim_root_hml"))
    assert sc["dataset_factory"].endswith("build_multistream_loaders")
    assert "backbone_lr" not in tr
    if rel == pt_tag:
        assert ds["mode"] == "sim_only"
        assert int(ds["sim_max_train"]) == 26464
        assert m["split_sizes"]["train"] == 26464, rel
    else:
        assert ds["mode"] == "real_only"
        assert scratch.get("init_from") == pt, rel
        assert scratch.get("freeze_backbone") is False
        assert scratch.get("reinit_head", True) is True
        k = rel.split("_k", 1)[1].split("_", 1)[0]
        if k == "full":
            assert float(ds["real_frac"]) == 1.0
        else:
            assert int(ds["real_shots"]) == int(k)
    print(f"OK {rel} f1={f1:.4f}")
print("[done] opp resnet", os.environ.get("POOL", ""), "tasks=7")
PY
