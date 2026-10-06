#!/bin/bash
# Official-pool class-quota sim PT → real k-shot full-ft for mhealth × tinyhar.
# Reuses ts_ssl_scratch.stratified_sim (original random.sample path unchanged).
# k=5 is the true gap; 10/20 in-sigma, included in the same PT.
#
# Cluster: sbatch run_mhealth_tinyhar_strat.sbatch
# Do not submit until smoke is signed off.
#SBATCH --job-name=mh_th_strat
#SBATCH --account=bijv-dtai-gh
#SBATCH --partition=ghx4
#SBATCH --time=04:00:00
#SBATCH --gres=gpu:1
#SBATCH --nodes=1
#SBATCH --ntasks=1
#SBATCH --cpus-per-task=8
#SBATCH --mem=64G
#SBATCH --output=/work/hdd/bgbj/miralemzhang/multistream_logs/ptft_mhealth_tinyhar_strat/%x_%j.out
set -euo pipefail

REPO_ROOT="${REPO_ROOT:-/projects/besp/miralemzhang/SensorSim-multistream}"
PKG_DIR="${PKG_DIR:-/work/hdd/bgbj/miralemzhang/multistream-scratch}"
DATASET_FACTORY="ts_ssl_scratch.stratified_sim:build_stratified_sim_loaders"
SCRATCH="$PKG_DIR/configs/scratch/tinyhar.yaml"
OUT_ROOT="${OUT_ROOT:-/work/hdd/bgbj/miralemzhang/multistream_scratch_out/ptft_mhealth_tinyhar_strat}"
CAP="${CAP:-26464}"
KSHOTS="${KSHOTS:-1 2 5 10 20 full}"
PPDA="${PPDA:-/projects/besp/miralemzhang/UniMTS_22lk/ppdaplus_22lk_v2}"
HML="${HML:-/work/nvme/besp/miralemzhang/hml3d_data_hml22_labeled}"

mkdir -p "$OUT_ROOT" /work/hdd/bgbj/miralemzhang/multistream_logs/ptft_mhealth_tinyhar_strat
export OUT_ROOT

if command -v module >/dev/null 2>&1; then
  module load "${ENV_MODULE:-python/miniforge3_pytorch/2.12.0}"
fi
cd "$REPO_ROOT"
export PYTHONPATH="$REPO_ROOT:$PKG_DIR:$HOME/.local/lib/python3.12/site-packages:${PYTHONPATH:-}"

CFG="$REPO_ROOT/ts_ssl/config/datasets/mhealth.yaml"
[[ -f "$CFG" ]] || { echo "missing $CFG" >&2; exit 1; }
[[ -f "$SCRATCH" ]] || { echo "missing $SCRATCH" >&2; exit 1; }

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
  local tag="$1"
  shift
  local out="$OUT_ROOT/$tag"
  if done_ok "$out/metadata.json"; then
    echo "[skip] $tag"
    return 0
  fi
  echo "===== $tag ====="
  python -m ts_ssl.scripts.run_multistream_full_finetune \
    --config "$REPO_ROOT/ts_ssl/config/multistream_full_finetune.yaml" \
    --config "$CFG" \
    --config "$SCRATCH" \
    --dataset-factory "$DATASET_FACTORY" \
    --output-dir "$out" \
    "$@"
}

echo "[preflight] mhealth tinyhar stratified cap=$CAP"
python - <<'PY'
import random
from collections import Counter
from ts_ssl.eval.multistream_datasets import DATASET_SPECS, _combined_sim_pool
from ts_ssl_scratch.stratified_sim import stratified_cap

ppda = "/projects/besp/miralemzhang/UniMTS_22lk/ppdaplus_22lk_v2"
hml = "/work/nvme/besp/miralemzhang/hml3d_data_hml22_labeled"
spec = DATASET_SPECS["mhealth"]
pool = _combined_sim_pool(spec, [(ppda, None), (hml, None)], "train")
random.seed(0)
cap = 26464
drawn = stratified_cap(pool, cap, spec.num_classes)
h = Counter(r[2] for r in drawn)
have = Counter(r[2] for r in pool)
print("mhealth n_pool", len(pool), "n_draw", len(drawn), "d", spec.num_classes)
print("pool_per_class", [have[c] for c in range(spec.num_classes)])
print("draw_per_class", [h[c] for c in range(spec.num_classes)])
print("class_names", list(spec.class_names))
assert len(drawn) == cap, len(drawn)
# rare classes (e.g. jump) may be shorter than equal quota; they must be fully used
for c in range(spec.num_classes):
    if have[c] < cap // spec.num_classes:
        assert h[c] == have[c], (c, h[c], have[c])
print("stratified_cap ok")
PY

[[ -d "$PPDA/sim" && -f "$PPDA/manifest.json" ]] || { echo "bad PPDA $PPDA" >&2; exit 1; }
[[ -d "$HML/sim" && -f "$HML/manifest.json" ]] || { echo "bad HML $HML" >&2; exit 1; }

pt_tag="official/pt_mhealth_tinyhar_strat"
run_one "$pt_tag" \
  multistream.dataset.mode=sim_only \
  multistream.dataset.sim_max_train="$CAP" \
  multistream.dataset.sim_root="$PPDA" \
  multistream.dataset.sim_root_hml="$HML" \
  multistream.dataset.seed=0 \
  multistream.training.seed=0
pt_ckpt="$OUT_ROOT/$pt_tag/best_joint_model.pt"
[[ -f "$pt_ckpt" ]] || { echo "missing PT $pt_ckpt" >&2; exit 1; }

for k in $KSHOTS; do
  if [[ "$k" == "full" ]]; then
    karg="multistream.dataset.real_frac=1.0"
  else
    karg="multistream.dataset.real_shots=$k"
  fi
  run_one "official/ft_mhealth_tinyhar_strat_k${k}_fullft_s0" \
    multistream.dataset.mode=real_only \
    $karg \
    "multistream.scratch.init_from=$pt_ckpt" \
    multistream.scratch.freeze_backbone=false \
    multistream.dataset.seed=0 \
    multistream.training.seed=0 \
    multistream.dataset.sim_root="$PPDA" \
    multistream.dataset.sim_root_hml="$HML"
done

echo "[done] OUT_ROOT=$OUT_ROOT"
python - <<'PY'
import json, os, math
root = os.environ["OUT_ROOT"]
n_ok = 0
for dp, _, fs in os.walk(root):
    if "metadata.json" not in fs:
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
