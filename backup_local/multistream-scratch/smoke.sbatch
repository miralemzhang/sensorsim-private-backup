#!/bin/bash
#SBATCH --job-name=scratch_smoke
#SBATCH --output=/work/hdd/bgbj/miralemzhang/multistream-scratch/scratch_smoke_%j.out
#SBATCH --time=00:20:00
#SBATCH --partition=ghx4-interactive
#SBATCH --gres=gpu:1
#SBATCH --nodes=1
#SBATCH --ntasks=1
#SBATCH --cpus-per-task=8
#SBATCH --mem=64G
set -uo pipefail

if command -v module >/dev/null 2>&1; then
  module load "${ENV_MODULE:-python/miniforge3_pytorch/2.12.0}"
fi
export PYTHONPATH="/projects/besp/miralemzhang/SensorSim-multistream:$HOME/.local/lib/python3.12/site-packages:${PYTHONPATH:-}"
cd /work/hdd/bgbj/miralemzhang/multistream-scratch

echo "=== ENV ==="
which python
python -c "import torch;print('torch',torch.__version__,'cuda',torch.cuda.is_available())"
python -c "import einops" 2>/dev/null || { echo "installing einops --user"; pip install --user -q einops; }
python -c "import thop" 2>/dev/null || { echo "installing thop --user"; pip install --user -q thop; }

echo "=== [1/4] DUMP real batch (same source as Inertia-1) ==="
python smoke_dump.py

echo "=== [2/4] TinyHAR ==="
python smoke_tinyhar.py || echo ">>> TINYHAR FAILED"

echo "=== [3/4] Attend-and-Discriminate ==="
python smoke_and.py || echo ">>> A&D FAILED"

echo "=== [4/4] IF-ConvTransformer ==="
python smoke_ifct.py || echo ">>> IFCT script errored"

echo "=== SMOKE DONE ==="
