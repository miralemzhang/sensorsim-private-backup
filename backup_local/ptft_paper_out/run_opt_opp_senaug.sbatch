#!/bin/bash
# Opportunity paper-pool senaug. Does not overwrite ptft_paper_out/{pt,ft}.
# cnn: stratified+senaug PT -> FT k=1,10 ; vanilla+senaug PT -> FT k=2.
# transformer: vanilla+senaug PT -> FT k=1,5,10,20.
# k=5/20/full cnn and transformer k=2/full are already near the blue line and are not rerun.
#SBATCH --job-name=opt_opp_aug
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

REPO_ROOT="${REPO_ROOT:-/projects/besp/miralemzhang/SensorSim-multistream}"
PKG_DIR="${PKG_DIR:-/work/hdd/bgbj/miralemzhang/multistream-scratch}"
BASE="${BASE:-/work/nvme/besp/miralemzhang/ptft_paper_out}"
OUT_ROOT="${OUT_ROOT:-$BASE/opt_senaug}"
PPDA="${PPDA:-/work/hdd/besp/miralemzhang/joint_pool_auto/paper/ppda}"
HML="${HML:-/work/hdd/besp/miralemzhang/joint_pool_auto/paper/hml}"
CAP="${CAP:-26464}"
PLAIN="ts_ssl.eval.multistream_datasets:build_multistream_loaders"
AUG="ts_ssl_scratch.sim_sensor_aug:build_sim_aug_loaders"
STRAT_AUG="opt_factories.strat_senaug:build_stratified_sim_aug_loaders"
DS_CFG="$REPO_ROOT/ts_ssl/config/datasets/opp_g.yaml"

mkdir -p "$OUT_ROOT" "$BASE/logs"
cd "$REPO_ROOT"
if command -v module >/dev/null 2>&1; then
  module load "${ENV_MODULE:-python/miniforge3_pytorch/2.12.0}"
fi
export PYTHONPATH="$BASE:$REPO_ROOT:$PKG_DIR:$HOME/.local/lib/python3.12/site-packages:${PYTHONPATH:-}"
unset PTFT_BACKBONE_LR || true
unset PTFT_MASK_CLASSES || true

[[ -f "$DS_CFG" ]] || { echo "missing $DS_CFG" >&2; exit 1; }
[[ -d "$PPDA/sim" && -f "$PPDA/manifest.json" ]] || { echo "bad paper PPDA" >&2; exit 1; }
[[ -d "$HML/sim" && -f "$HML/manifest.json" ]] || { echo "bad paper HML" >&2; exit 1; }
python - <<'PY'
import opt_factories.strat_senaug as m
assert callable(m.build_stratified_sim_aug_loaders)
print("[opt] strat_senaug import ok")
PY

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
  echo "===== $tag ====="
  unset PTFT_BACKBONE_LR || true
  unset PTFT_MASK_CLASSES || true
  python -m ts_ssl.scripts.run_multistream_full_finetune \
    --config "$REPO_ROOT/ts_ssl/config/multistream_full_finetune.yaml" \
    --config "$DS_CFG" \
    --config "$scratch" \
    --dataset-factory "$factory" \
    --output-dir "$out" \
    "$@"
}

ft_from() {
  local tag="$1" scratch="$2" pt="$3" k="$4"
  local karg
  if [[ "$k" == "full" ]]; then
    karg="multistream.dataset.real_frac=1.0"
  else
    karg="multistream.dataset.real_shots=$k"
  fi
  run_one "$tag" "$scratch" "$PLAIN" \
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

echo "[opt] opp senaug cap=$CAP PPDA=$PPDA HML=$HML"
python - <<'PY'
import torch
print("[opt] gpu", torch.cuda.is_available(), torch.cuda.get_device_name(0) if torch.cuda.is_available() else None)
PY

CNN="$PKG_DIR/configs/scratch/cnn1d.yaml"
TF="$PKG_DIR/configs/scratch/transformer.yaml"
[[ -f "$CNN" && -f "$TF" ]] || { echo "missing scratch yaml" >&2; exit 1; }

run_one "pt/opp_g_cnn1d_strat_senaug" "$CNN" "$STRAT_AUG" \
  multistream.dataset.mode=sim_only \
  multistream.dataset.sim_max_train="$CAP" \
  multistream.dataset.sim_root="$PPDA" \
  multistream.dataset.sim_root_hml="$HML" \
  multistream.dataset.seed=0 \
  multistream.training.seed=0
PT_CNN_STRAT="$OUT_ROOT/pt/opp_g_cnn1d_strat_senaug/best_joint_model.pt"
[[ -f "$PT_CNN_STRAT" ]] || { echo "missing $PT_CNN_STRAT" >&2; exit 1; }
ft_from "ft/opp_g_cnn1d_k1_strat_senaug" "$CNN" "$PT_CNN_STRAT" 1
ft_from "ft/opp_g_cnn1d_k10_strat_senaug" "$CNN" "$PT_CNN_STRAT" 10

run_one "pt/opp_g_cnn1d_vanilla_senaug" "$CNN" "$AUG" \
  multistream.dataset.mode=sim_only \
  multistream.dataset.sim_max_train="$CAP" \
  multistream.dataset.sim_root="$PPDA" \
  multistream.dataset.sim_root_hml="$HML" \
  multistream.dataset.seed=0 \
  multistream.training.seed=0
PT_CNN_VAN="$OUT_ROOT/pt/opp_g_cnn1d_vanilla_senaug/best_joint_model.pt"
[[ -f "$PT_CNN_VAN" ]] || { echo "missing $PT_CNN_VAN" >&2; exit 1; }
ft_from "ft/opp_g_cnn1d_k2_vanilla_senaug" "$CNN" "$PT_CNN_VAN" 2

run_one "pt/opp_g_transformer_vanilla_senaug" "$TF" "$AUG" \
  multistream.dataset.mode=sim_only \
  multistream.dataset.sim_max_train="$CAP" \
  multistream.dataset.sim_root="$PPDA" \
  multistream.dataset.sim_root_hml="$HML" \
  multistream.dataset.seed=0 \
  multistream.training.seed=0
PT_TF="$OUT_ROOT/pt/opp_g_transformer_vanilla_senaug/best_joint_model.pt"
[[ -f "$PT_TF" ]] || { echo "missing $PT_TF" >&2; exit 1; }
for k in 1 5 10 20; do
  ft_from "ft/opp_g_transformer_k${k}_vanilla_senaug" "$TF" "$PT_TF" "$k"
done

python - "$OUT_ROOT" "$PT_CNN_STRAT" "$PT_CNN_VAN" "$PT_TF" <<'PY'
import json, math, sys
from pathlib import Path
root = Path(sys.argv[1])
pts = {"cnn_strat": sys.argv[2], "cnn_van": sys.argv[3], "tf": sys.argv[4]}
rows = [
    ("pt/opp_g_cnn1d_strat_senaug", "cnn1d", "sim_only", None, "build_stratified_sim_aug_loaders", None),
    ("ft/opp_g_cnn1d_k1_strat_senaug", "cnn1d", "real_only", "1", "build_multistream_loaders", "cnn_strat"),
    ("ft/opp_g_cnn1d_k10_strat_senaug", "cnn1d", "real_only", "10", "build_multistream_loaders", "cnn_strat"),
    ("pt/opp_g_cnn1d_vanilla_senaug", "cnn1d", "sim_only", None, "build_sim_aug_loaders", None),
    ("ft/opp_g_cnn1d_k2_vanilla_senaug", "cnn1d", "real_only", "2", "build_multistream_loaders", "cnn_van"),
    ("pt/opp_g_transformer_vanilla_senaug", "transformer", "sim_only", None, "build_sim_aug_loaders", None),
]
for k in ("1", "5", "10", "20"):
    rows.append((f"ft/opp_g_transformer_k{k}_vanilla_senaug", "transformer", "real_only", k, "build_multistream_loaders", "tf"))
assert len(rows) == 10, len(rows)
for rel, model, mode, k, fac_suffix, pt_key in rows:
    m = json.loads((root/rel/"metadata.json").read_text())
    sc = m["resolved_config"]["multistream"]
    ds, scratch = sc["dataset"], sc["scratch"]
    f1 = float(m["metrics"]["f1_macro"])
    assert math.isfinite(f1), rel
    assert scratch["model"] == model, (rel, scratch["model"])
    assert ds["name"] == "Opp_g" and ds["mode"] == mode, rel
    assert ds["seed"] == 0 and sc["training"]["seed"] == 0
    assert sc["training"]["lr"] == 0.001 and sc["training"]["weight_decay"] == 0.0001
    assert "paper/ppda" in ds["sim_root"] and "paper/hml" in ds["sim_root_hml"], (rel, ds["sim_root"], ds.get("sim_root_hml"))
    assert sc["dataset_factory"].endswith(fac_suffix), (rel, sc["dataset_factory"])
    assert "backbone_lr" not in sc["training"], rel
    if mode == "sim_only":
        assert int(ds["sim_max_train"]) == 26464
        assert m["split_sizes"]["train"] == 26464, rel
    else:
        assert int(ds["real_shots"]) == int(k), rel
        assert scratch.get("reinit_head", True) is True
        assert scratch.get("freeze_backbone") is False
        assert scratch.get("init_from") == pts[pt_key], rel
    print(f"OK {rel} f1={f1:.4f} model={model}")
print("[done] opp senaug tasks=10")
PY
