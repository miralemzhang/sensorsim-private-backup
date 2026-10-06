#!/bin/bash
# Paper-pool full orange line. One dataset per Slurm job.
# Every dataset x model x k is trained fresh on the paper pools.
# Existing paper checkpoints are not reused.
# Protocol matches the official blue-line method at that point:
#   cap 26464, seed 0, 200 epochs (warmup 10 + cosine 190),
#   lr 1e-3, wd 1e-4, inv_sqrt CE, full-ft.
#SBATCH --job-name=paper_full
#SBATCH --account=bijv-dtai-gh
#SBATCH --partition=ghx4
#SBATCH --time=10:00:00
#SBATCH --gres=gpu:1
#SBATCH --nodes=1
#SBATCH --ntasks=1
#SBATCH --cpus-per-task=8
#SBATCH --mem=64G
#SBATCH --output=/work/nvme/besp/miralemzhang/ptft_paper_out/logs/%x_%j.out
set -euo pipefail
unset PTFT_BACKBONE_LR || true

DS="${1:?dataset name}"
REPO_ROOT="${REPO_ROOT:-/projects/besp/miralemzhang/SensorSim-multistream}"
PKG_DIR="${PKG_DIR:-/work/hdd/bgbj/miralemzhang/multistream-scratch}"
OUT_ROOT="${OUT_ROOT:-/work/nvme/besp/miralemzhang/ptft_paper_out}"
TASKS="${TASKS:-$OUT_ROOT/tasks.tsv}"
PPDA="${PPDA:-/work/hdd/besp/miralemzhang/joint_pool_auto/paper/ppda}"
HML="${HML:-/work/hdd/besp/miralemzhang/joint_pool_auto/paper/hml}"
CAP="${CAP:-26464}"
BB_LR="${BB_LR:-1.0e-5}"
PLAIN="ts_ssl.eval.multistream_datasets:build_multistream_loaders"
STRAT="ts_ssl_scratch.stratified_sim:build_stratified_sim_loaders"
AUG="ts_ssl_scratch.sim_sensor_aug:build_sim_aug_loaders"

mkdir -p "$OUT_ROOT/logs"
export OUT_ROOT

if command -v module >/dev/null 2>&1; then
  module load "${ENV_MODULE:-python/miniforge3_pytorch/2.12.0}"
fi
cd "$REPO_ROOT"
export PYTHONPATH="$REPO_ROOT:$PKG_DIR:$HOME/.local/lib/python3.12/site-packages:${PYTHONPATH:-}"
unset PTFT_BACKBONE_LR || true

[[ -d "$PPDA/sim" && -f "$PPDA/manifest.json" ]] || { echo "bad paper PPDA $PPDA" >&2; exit 1; }
[[ -d "$HML/sim" && -f "$HML/manifest.json" ]] || { echo "bad paper HML $HML" >&2; exit 1; }
[[ -f "$TASKS" ]] || { echo "missing $TASKS" >&2; exit 1; }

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
    x = float(json.load(open(p)).get("metrics", {}).get("f1_macro"))
except Exception:
    sys.exit(1)
sys.exit(0 if math.isfinite(x) else 1)
PY
}

ckpt_for() {
  local key="$1" ds model kind
  IFS='|' read -r ds model kind <<< "$key"
  echo "$OUT_ROOT/pt/${ds}_${model}_${kind}/best_joint_model.pt"
}

run_one() {
  local tag="$1" ds_cfg="$2" scratch="$3" factory="$4"
  shift 4
  local out="$OUT_ROOT/$tag"
  mkdir -p "$out"
  if done_ok "$out/metadata.json"; then
    echo "[skip] $tag"
    return 0
  fi
  echo "===== $tag  hook=${PTFT_BACKBONE_LR:-} ====="
  python -m ts_ssl.scripts.run_multistream_full_finetune \
    --config "$REPO_ROOT/ts_ssl/config/multistream_full_finetune.yaml" \
    --config "$ds_cfg" \
    --config "$scratch" \
    --dataset-factory "$factory" \
    --output-dir "$out" \
    "$@"
}

echo "[full] dataset=$DS cap=$CAP PPDA=$PPDA HML=$HML"
echo "[full] gpu=$(python -c 'import torch; print(torch.cuda.is_available(), torch.cuda.get_device_name(0) if torch.cuda.is_available() else None)')"

n_run=0
while IFS=$'\t' read -r role dataset model k method factory reinit hook pt_key out_rel scratch; do
  [[ "$role" == "role" ]] && continue
  [[ "$dataset" == "$DS" ]] || continue
  n_run=$((n_run + 1))
  CFG="$(cfg_for "$dataset")"
  SCRATCH="$PKG_DIR/configs/scratch/${scratch}.yaml"
  [[ -f "$SCRATCH" ]] || { echo "missing $SCRATCH" >&2; exit 1; }
  case "$factory" in
    strat) FAC="$STRAT" ;;
    aug) FAC="$AUG" ;;
    plain) FAC="$PLAIN" ;;
    *) echo "bad factory $factory" >&2; exit 1 ;;
  esac
  unset PTFT_BACKBONE_LR || true
  if [[ "$role" == "pt" ]]; then
    run_one "$out_rel" "$CFG" "$SCRATCH" "$FAC" \
      multistream.dataset.mode=sim_only \
      multistream.dataset.sim_max_train="$CAP" \
      multistream.dataset.sim_root="$PPDA" \
      multistream.dataset.sim_root_hml="$HML" \
      multistream.dataset.seed=0 \
      multistream.training.seed=0
    [[ -f "$OUT_ROOT/$out_rel/best_joint_model.pt" ]] || { echo "missing PT $out_rel" >&2; exit 1; }
    continue
  fi
  PT="$(ckpt_for "$pt_key")"
  [[ -f "$PT" ]] || { echo "missing init $PT for $out_rel" >&2; exit 1; }
  if [[ "$k" == "full" ]]; then
    KARG="multistream.dataset.real_frac=1.0"
  else
    KARG="multistream.dataset.real_shots=$k"
  fi
  EXTRA=()
  if [[ "$reinit" == "false" ]]; then
    EXTRA+=(multistream.scratch.reinit_head=false)
  elif [[ "$reinit" == "true" ]]; then
    EXTRA+=(multistream.scratch.reinit_head=true)
  fi
  if [[ "$hook" == "1" ]]; then
    export PTFT_BACKBONE_LR="$BB_LR"
    EXTRA+=("multistream.training.backbone_lr=$BB_LR")
  fi
  run_one "$out_rel" "$CFG" "$SCRATCH" "$FAC" \
    multistream.dataset.mode=real_only \
    "$KARG" \
    "multistream.scratch.init_from=$PT" \
    multistream.scratch.freeze_backbone=false \
    multistream.dataset.seed=0 \
    multistream.training.seed=0 \
    multistream.dataset.sim_root="$PPDA" \
    multistream.dataset.sim_root_hml="$HML" \
    "${EXTRA[@]}"
  unset PTFT_BACKBONE_LR || true
done < "$TASKS"

echo "[done] dataset=$DS tasks=$n_run OUT_ROOT=$OUT_ROOT"
