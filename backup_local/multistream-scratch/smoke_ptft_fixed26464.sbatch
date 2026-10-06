#!/bin/bash
#SBATCH --job-name=smoke_rfix
#SBATCH --account=bijv-dtai-gh
#SBATCH --partition=ghx4
#SBATCH --time=00:40:00
#SBATCH --gres=gpu:1
#SBATCH --nodes=1
#SBATCH --ntasks=1
#SBATCH --cpus-per-task=8
#SBATCH --mem=110G
#SBATCH --output=/work/hdd/bgbj/miralemzhang/multistream_logs/ptft_fixed26464/smoke_%j.out
set -euo pipefail

REPO_ROOT="/projects/besp/miralemzhang/SensorSim-multistream"
PKG_DIR="/work/hdd/bgbj/miralemzhang/multistream-scratch"
HML="/work/nvme/besp/miralemzhang/hml3d_data_hml22_labeled"
OUT_ROOT="/work/hdd/bgbj/miralemzhang/multistream_scratch_out/ptft_fixed26464/_smoke"
CAP=26464
SMOKE_EP="multistream.training.epochs=2 multistream.training.scheduler.warmup_epochs=1 multistream.training.scheduler.cosine_epochs=1 multistream.training.early_stopping.min_epochs=1"

mkdir -p "$OUT_ROOT" /work/hdd/bgbj/miralemzhang/multistream_logs/ptft_fixed26464

module load python/miniforge3_pytorch/2.12.0
cd "$REPO_ROOT"
export PYTHONPATH="$REPO_ROOT:$PKG_DIR:$HOME/.local/lib/python3.12/site-packages:${PYTHONPATH:-}"

CFG="$REPO_ROOT/ts_ssl/config/datasets/mhealth.yaml"
SCRATCH="$PKG_DIR/configs/scratch/tinyhar.yaml"
PT_DIR="$OUT_ROOT/pt_mhealth_tinyhar_rfix"
FT_DIR="$OUT_ROOT/ft_mhealth_tinyhar_rfix_k1_fullft_s0"
rm -rf "$PT_DIR" "$FT_DIR"

echo "=== SMOKE PT tinyhar mhealth cap=$CAP 2 epochs ==="
python -m ts_ssl.scripts.run_multistream_full_finetune \
  --config "$REPO_ROOT/ts_ssl/config/multistream_full_finetune.yaml" \
  --config "$CFG" \
  --config "$SCRATCH" \
  --dataset-factory ts_ssl.eval.multistream_datasets:build_multistream_loaders \
  --output-dir "$PT_DIR" \
  multistream.dataset.mode=sim_only \
  multistream.dataset.sim_max_train=$CAP \
  multistream.dataset.sim_root_hml=$HML \
  multistream.dataset.seed=0 \
  multistream.training.seed=0 \
  $SMOKE_EP

python - <<'PY'
import json, sys
p = "/work/hdd/bgbj/miralemzhang/multistream_scratch_out/ptft_fixed26464/_smoke/pt_mhealth_tinyhar_rfix/metadata.json"
m = json.load(open(p))
n = int(m["split_sizes"]["train"])
print("PT train=", n, "classes=", m["num_classes"], "streams=", m["stream_names"])
print("PT metrics", {k: m["metrics"].get(k) for k in ("f1_macro", "accuracy")})
if n != 26464:
    print("FAIL expected train=26464", file=sys.stderr)
    sys.exit(1)
if int(m["num_classes"]) != 12:
    print("FAIL expected 12 classes", file=sys.stderr)
    sys.exit(1)
print("PT SMOKE OK")
PY

echo "=== SMOKE FT k=1 from PT ckpt ==="
python -m ts_ssl.scripts.run_multistream_full_finetune \
  --config "$REPO_ROOT/ts_ssl/config/multistream_full_finetune.yaml" \
  --config "$CFG" \
  --config "$SCRATCH" \
  --dataset-factory ts_ssl.eval.multistream_datasets:build_multistream_loaders \
  --output-dir "$FT_DIR" \
  multistream.dataset.mode=real_only \
  multistream.dataset.real_shots=1 \
  multistream.scratch.init_from="$PT_DIR/best_joint_model.pt" \
  multistream.scratch.freeze_backbone=false \
  multistream.dataset.seed=0 \
  multistream.training.seed=0 \
  $SMOKE_EP

python - <<'PY'
import json, sys
p = "/work/hdd/bgbj/miralemzhang/multistream_scratch_out/ptft_fixed26464/_smoke/ft_mhealth_tinyhar_rfix_k1_fullft_s0/metadata.json"
m = json.load(open(p))
n = int(m["split_sizes"]["train"])
print("FT train=", n, "classes=", m["num_classes"])
print("FT metrics", {k: m["metrics"].get(k) for k in ("f1_macro", "accuracy")})
# mhealth 12 classes, k=1 -> 12 real shots
if n != 12:
    print("FAIL expected FT train=12 (k=1 x 12 classes), got", n, file=sys.stderr)
    sys.exit(1)
init = m.get("pretrained_checkpoint", "")
if "pt_mhealth_tinyhar_rfix" not in str(init):
    print("FAIL init_from not PT ckpt:", init, file=sys.stderr)
    sys.exit(1)
print("FT SMOKE OK")
PY

echo "=== ALL SMOKE OK cap=$CAP ==="
