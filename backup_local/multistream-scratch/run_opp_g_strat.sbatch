#!/bin/bash
# One GPU, serial: class-quota sim_only cap on opp_g (official 22lk + paper-only).
# New factory ts_ssl_scratch.stratified_sim — original random.sample path unchanged.
# Same protocol as ptft_fixed26464 (cap=26464, seed=0, full-ft, reinit_head default).
#
# Interactive:  bash run_opp_g_strat.sbatch
# Cluster:      sbatch run_opp_g_strat.sbatch
#SBATCH --job-name=oppg_strat
#SBATCH --account=bijv-dtai-gh
#SBATCH --partition=ghx4
#SBATCH --time=06:00:00
#SBATCH --gres=gpu:1
#SBATCH --nodes=1
#SBATCH --ntasks=1
#SBATCH --cpus-per-task=8
#SBATCH --mem=110G
#SBATCH --output=/work/hdd/bgbj/miralemzhang/multistream_logs/ptft_opp_g_strat/%x_%j.out
set -euo pipefail

REPO_ROOT="${REPO_ROOT:-/projects/besp/miralemzhang/SensorSim-multistream}"
PKG_DIR="${PKG_DIR:-/work/hdd/bgbj/miralemzhang/multistream-scratch}"
DATASET_FACTORY="ts_ssl_scratch.stratified_sim:build_stratified_sim_loaders"
OUT_ROOT="${OUT_ROOT:-/work/hdd/bgbj/miralemzhang/multistream_scratch_out/ptft_opp_g_strat}"
CAP="${CAP:-26464}"
KSHOTS="${KSHOTS:-1 2 5 10 20 full}"
# attend first: the red-box cell. Others are cheap on opp_g.
MODELS="${MODELS:-attend tinyhar deepconvlstm cnn1d transformer}"
DATASETS="${DATASETS:-opp_g}"

OFF_PPDA="${OFF_PPDA:-/projects/besp/miralemzhang/UniMTS_22lk/ppdaplus_22lk_v2}"
OFF_HML="${OFF_HML:-/work/nvme/besp/miralemzhang/hml3d_data_hml22_labeled}"
PAPER_PPDA="${PAPER_PPDA:-/work/hdd/besp/miralemzhang/joint_pool_auto/paper/ppda}"
PAPER_HML="${PAPER_HML:-/work/hdd/besp/miralemzhang/joint_pool_auto/paper/hml}"

mkdir -p "$OUT_ROOT" /work/hdd/bgbj/miralemzhang/multistream_logs/ptft_opp_g_strat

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
  local tag="$1" ds_cfg="$2" scratch="$3"
  shift 3
  local out="$OUT_ROOT/$tag"
  if done_ok "$out/metadata.json"; then
    echo "[skip] $tag"
    return 0
  fi
  echo "===== $tag ====="
  python -m ts_ssl.scripts.run_multistream_full_finetune \
    --config "$REPO_ROOT/ts_ssl/config/multistream_full_finetune.yaml" \
    --config "$ds_cfg" \
    --config "$scratch" \
    --dataset-factory "$DATASET_FACTORY" \
    --output-dir "$out" \
    "$@"
}

echo "[preflight] stratified_sim cap=$CAP models=$MODELS datasets=$DATASETS"
python - <<'PY'
import random
from ts_ssl.eval.multistream_datasets import DATASET_SPECS, _combined_sim_pool
from ts_ssl_scratch.stratified_sim import stratified_cap

ppda = "/projects/besp/miralemzhang/UniMTS_22lk/ppdaplus_22lk_v2"
hml = "/work/nvme/besp/miralemzhang/hml3d_data_hml22_labeled"
spec = DATASET_SPECS["Opp_g"]
pool = _combined_sim_pool(spec, [(ppda, None), (hml, None)], "train")
random.seed(0)
cap = 26464
drawn = stratified_cap(pool, cap, spec.num_classes)
from collections import Counter
h = Counter(r[2] for r in drawn)
print("opp_g n_pool", len(pool), "n_draw", len(drawn), "per_class", [h[c] for c in range(spec.num_classes)])
assert len(drawn) == cap, len(drawn)
# all 4 classes have >> 6616 in the pool, so exact equal split
q = cap // spec.num_classes
assert all(h[c] == q for c in range(spec.num_classes)), dict(h)
print("stratified_cap ok  quota", q)
PY

for eng in official paper; do
  if [[ "$eng" == "official" ]]; then
    PPDA="$OFF_PPDA"; HML="$OFF_HML"
  else
    PPDA="$PAPER_PPDA"; HML="$PAPER_HML"
  fi
  [[ -d "$PPDA/sim" && -f "$PPDA/manifest.json" ]] || { echo "bad PPDA $PPDA" >&2; exit 1; }
  [[ -d "$HML/sim"  && -f "$HML/manifest.json"  ]] || { echo "bad HML $HML" >&2; exit 1; }

  for ds in $DATASETS; do
    CFG="$(cfg_for "$ds")"
    for model in $MODELS; do
      SCRATCH="$PKG_DIR/configs/scratch/${model}.yaml"
      [[ -f "$SCRATCH" ]] || { echo "missing $SCRATCH" >&2; exit 1; }
      pt_tag="${eng}/pt_${ds}_${model}_strat"
      run_one "$pt_tag" "$CFG" "$SCRATCH" \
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
        ft_tag="${eng}/ft_${ds}_${model}_strat_k${k}_fullft_s0"
        # shellcheck disable=SC2086
        run_one "$ft_tag" "$CFG" "$SCRATCH" \
          multistream.dataset.mode=real_only \
          $karg \
          "multistream.scratch.init_from=$pt_ckpt" \
          multistream.scratch.freeze_backbone=false \
          multistream.dataset.seed=0 \
          multistream.training.seed=0
      done
    done
  done
done

echo "[done] OUT_ROOT=$OUT_ROOT"
