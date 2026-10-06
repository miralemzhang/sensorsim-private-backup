#!/bin/bash
# GPU smoke for the three round-21 probes. Tiny cap / 2 epochs. Does not write
# into the full-job output dirs. Not a substitute for the full sbatches.
#
# Cluster: sbatch run_round21_smoke.sbatch
#SBATCH --job-name=ptft_smk21
#SBATCH --account=bijv-dtai-gh
#SBATCH --partition=ghx4
#SBATCH --time=00:25:00
#SBATCH --gres=gpu:1
#SBATCH --nodes=1
#SBATCH --ntasks=1
#SBATCH --cpus-per-task=8
#SBATCH --mem=64G
#SBATCH --output=/work/hdd/bgbj/miralemzhang/multistream_logs/ptft_round21_smoke/%x_%j.out
set -euo pipefail

REPO_ROOT="${REPO_ROOT:-/projects/besp/miralemzhang/SensorSim-multistream}"
PKG_DIR="${PKG_DIR:-/work/hdd/bgbj/miralemzhang/multistream-scratch}"
OUT_ROOT="${OUT_ROOT:-/work/hdd/bgbj/miralemzhang/multistream_scratch_out/ptft_round21_smoke}"
BASE_PT="${BASE_PT:-/work/hdd/bgbj/miralemzhang/multistream_scratch_out/ptft_fixed26464}"
PPDA="${PPDA:-/projects/besp/miralemzhang/UniMTS_22lk/ppdaplus_22lk_v2}"
HML="${HML:-/work/nvme/besp/miralemzhang/hml3d_data_hml22_labeled}"
BB_LR="${BB_LR:-1.0e-5}"

SMOKE=(
  multistream.training.epochs=2
  multistream.training.scheduler.warmup_epochs=1
  multistream.training.scheduler.cosine_epochs=1
  "multistream.training.early_stopping.min_epochs=1"
  "multistream.training.early_stopping.patience=1"
  "multistream.dataset.num_workers=2"
)

mkdir -p "$OUT_ROOT" /work/hdd/bgbj/miralemzhang/multistream_logs/ptft_round21_smoke
export OUT_ROOT

if command -v module >/dev/null 2>&1; then
  module load "${ENV_MODULE:-python/miniforge3_pytorch/2.12.0}"
fi
cd "$REPO_ROOT"
export PYTHONPATH="$REPO_ROOT:$PKG_DIR:$HOME/.local/lib/python3.12/site-packages:${PYTHONPATH:-}"
unset PTFT_BACKBONE_LR || true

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
  local tag="$1" ds_cfg="$2" scratch="$3" factory="$4"
  shift 4
  local out="$OUT_ROOT/$tag"
  if done_ok "$out/metadata.json"; then
    echo "[skip] $tag"
    return 0
  fi
  echo "===== SMOKE $tag ====="
  python -m ts_ssl.scripts.run_multistream_full_finetune \
    --config "$REPO_ROOT/ts_ssl/config/multistream_full_finetune.yaml" \
    --config "$ds_cfg" \
    --config "$scratch" \
    --dataset-factory "$factory" \
    --output-dir "$out" \
    "${SMOKE[@]}" \
    "$@"
}

echo "[smoke] gpu=$(python -c 'import torch; print(torch.cuda.is_available(), torch.cuda.get_device_name(0) if torch.cuda.is_available() else None)')"

# A: mhealth tinyhar stratified PT cap=512 + FT k=5
run_one "A/pt_mhealth_tinyhar_strat" \
  "$REPO_ROOT/ts_ssl/config/datasets/mhealth.yaml" \
  "$PKG_DIR/configs/scratch/tinyhar.yaml" \
  "ts_ssl_scratch.stratified_sim:build_stratified_sim_loaders" \
  multistream.dataset.mode=sim_only \
  multistream.dataset.sim_max_train=512 \
  multistream.dataset.sim_root="$PPDA" \
  multistream.dataset.sim_root_hml="$HML" \
  multistream.dataset.seed=0 \
  multistream.training.seed=0
pt_a="$OUT_ROOT/A/pt_mhealth_tinyhar_strat/best_joint_model.pt"
[[ -f "$pt_a" ]] || { echo "missing $pt_a" >&2; exit 1; }
run_one "A/ft_mhealth_tinyhar_strat_k5" \
  "$REPO_ROOT/ts_ssl/config/datasets/mhealth.yaml" \
  "$PKG_DIR/configs/scratch/tinyhar.yaml" \
  "ts_ssl.eval.multistream_datasets:build_multistream_loaders" \
  multistream.dataset.mode=real_only \
  multistream.dataset.real_shots=5 \
  "multistream.scratch.init_from=$pt_a" \
  multistream.scratch.freeze_backbone=false \
  multistream.dataset.seed=0 \
  multistream.training.seed=0

# B: har70plus DCL disc-LR, reuse full vanilla PT, k=1
export PTFT_BACKBONE_LR="$BB_LR"
run_one "B/ft_har70plus_deepconvlstm_k1_disclr" \
  "$REPO_ROOT/ts_ssl/config/datasets/har70plus.yaml" \
  "$PKG_DIR/configs/scratch/deepconvlstm.yaml" \
  "ts_ssl.eval.multistream_datasets:build_multistream_loaders" \
  multistream.dataset.mode=real_only \
  multistream.dataset.real_shots=1 \
  "multistream.scratch.init_from=$BASE_PT/pt_har70plus_deepconvlstm_rfix/best_joint_model.pt" \
  multistream.scratch.freeze_backbone=false \
  multistream.scratch.reinit_head=true \
  "multistream.training.backbone_lr=$BB_LR" \
  multistream.dataset.seed=0 \
  multistream.training.seed=0 \
  multistream.dataset.sim_root="$PPDA" \
  multistream.dataset.sim_root_hml="$HML"
unset PTFT_BACKBONE_LR || true

# C: resnet1d GN, har70plus (Cin=6) PT cap=256 + FT k=5; shoaib (Cin=15) PT only
run_one "C/pt_har70plus_resnet1d" \
  "$REPO_ROOT/ts_ssl/config/datasets/har70plus.yaml" \
  "$PKG_DIR/configs/scratch/resnet1d.yaml" \
  "ts_ssl.eval.multistream_datasets:build_multistream_loaders" \
  multistream.dataset.mode=sim_only \
  multistream.dataset.sim_max_train=256 \
  multistream.dataset.sim_root="$PPDA" \
  multistream.dataset.sim_root_hml="$HML" \
  multistream.dataset.seed=0 \
  multistream.training.seed=0
pt_c="$OUT_ROOT/C/pt_har70plus_resnet1d/best_joint_model.pt"
[[ -f "$pt_c" ]] || { echo "missing $pt_c" >&2; exit 1; }
run_one "C/ft_har70plus_resnet1d_k5" \
  "$REPO_ROOT/ts_ssl/config/datasets/har70plus.yaml" \
  "$PKG_DIR/configs/scratch/resnet1d.yaml" \
  "ts_ssl.eval.multistream_datasets:build_multistream_loaders" \
  multistream.dataset.mode=real_only \
  multistream.dataset.real_shots=5 \
  "multistream.scratch.init_from=$pt_c" \
  multistream.scratch.freeze_backbone=false \
  multistream.dataset.seed=0 \
  multistream.training.seed=0

SHO_CFG="$REPO_ROOT/ts_ssl/config/datasets/shoaib.yaml"
[[ -f "$SHO_CFG" ]] || SHO_CFG="$PKG_DIR/configs/datasets/shoaib.yaml"
run_one "C/pt_shoaib_resnet1d" \
  "$SHO_CFG" \
  "$PKG_DIR/configs/scratch/resnet1d.yaml" \
  "ts_ssl.eval.multistream_datasets:build_multistream_loaders" \
  multistream.dataset.mode=sim_only \
  multistream.dataset.sim_max_train=256 \
  multistream.dataset.sim_root="$PPDA" \
  multistream.dataset.sim_root_hml="$HML" \
  multistream.dataset.seed=0 \
  multistream.training.seed=0

echo "[done] OUT_ROOT=$OUT_ROOT"
python - <<'PY'
import json, os, math
root = os.environ["OUT_ROOT"]
n_ok = n_miss = 0
for dp, _, fs in os.walk(root):
    if "metadata.json" not in fs:
        continue
    p = os.path.join(dp, "metadata.json")
    try:
        m = json.load(open(p))
        v = m.get("metrics", {}).get("f1_macro")
        ok = v is not None and math.isfinite(float(v))
        extra = ""
        if ok:
            extra = f" f1={float(v):.4f} ep={m.get('epochs_ran')} ntr={m.get('split_sizes',{}).get('train')}"
    except Exception:
        ok = False
        extra = ""
    print(("OK " if ok else "BAD") + os.path.relpath(dp, root) + extra)
    n_ok += int(ok)
    n_miss += int(not ok)
print(f"complete ok={n_ok} bad={n_miss}")
if n_ok < 6 or n_miss:
    raise SystemExit(1)
PY
