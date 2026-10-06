#!/bin/bash
#SBATCH --job-name=hml_resume_test
#SBATCH --output=/work/hdd/bgbj/miralemzhang/multistream-scratch/hml_retrieval_out/logs/resume_equiv_%j.out
#SBATCH --account=bhhn-dtai-gh
#SBATCH --time=00:20:00
#SBATCH --partition=ghx4
#SBATCH --gres=gpu:2
#SBATCH --nodes=1
#SBATCH --ntasks=1
#SBATCH --cpus-per-task=24
#SBATCH --mem=64G
set -euo pipefail

module load python/miniforge3_pytorch/2.12.0
ROOT=/work/hdd/bgbj/miralemzhang/multistream-scratch
OUT=$ROOT/hml_retrieval_out/ddp_resume_equiv_${SLURM_JOB_ID}
export PYTHONPATH="$ROOT:$HOME/.local/lib/python3.12/site-packages:${PYTHONPATH:-}"
cd "$ROOT"

common=(--config hml_retrieval/configs/base.yaml --backbone cnn1d --modality acc
        --max-steps-per-epoch 1 --limit-train 64 --limit-val 8)

torchrun --standalone --nproc_per_node=2 -m hml_retrieval.train \
  "${common[@]}" --output-dir "$OUT/full" --max-epochs 2
torchrun --standalone --nproc_per_node=2 -m hml_retrieval.train \
  "${common[@]}" --output-dir "$OUT/split" --max-epochs 1
torchrun --standalone --nproc_per_node=2 -m hml_retrieval.train \
  "${common[@]}" --output-dir "$OUT/split" --max-epochs 2 \
  --resume "$OUT/split/last.pt"

python - "$OUT" <<'PY'
import sys
from pathlib import Path
import torch

root = Path(sys.argv[1])
full = torch.load(root / "full/last.pt", map_location="cpu", weights_only=False)
split = torch.load(root / "split/last.pt", map_location="cpu", weights_only=False)
errors = []
for section in ("model", "criterion"):
    for key, value in full[section].items():
        errors.append(float((value - split[section][key]).abs().max()))
maximum = max(errors)
print(f"DDP_RESUME_MAX_ABS_DIFF={maximum}")
# Independent CUDA/DDP launches can differ at floating-point reduction order.
# This threshold verifies state/RNG restoration without claiming bitwise CUDA determinism.
if maximum > 2e-4:
    raise SystemExit("DDP resume exceeds the numerical-equivalence threshold")
print("DDP_RESUME_NUMERICALLY_EQUIVALENT")
PY
