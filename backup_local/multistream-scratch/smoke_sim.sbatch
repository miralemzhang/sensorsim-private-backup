#!/bin/bash
#SBATCH --job-name=scratch_smoke_sim
#SBATCH --output=/work/hdd/bgbj/miralemzhang/multistream-scratch/scratch_smoke_sim_%j.out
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
python -c "import torch;print('torch',torch.__version__,'cuda',torch.cuda.is_available())"

SIM_NPZ=/work/hdd/bgbj/miralemzhang/multistream-scratch/smoke_batch_sim.npz
MIX_NPZ=/work/hdd/bgbj/miralemzhang/multistream-scratch/smoke_batch_mix.npz

echo "=== [1] DUMP sim_only batch ==="
MODE=sim_only OUT=$SIM_NPZ python smoke_dump.py

echo "=== [2] DUMP real_plus_sim (ratio=2.0) batch ==="
MODE=real_plus_sim SIM_RATIO=2.0 OUT=$MIX_NPZ python smoke_dump.py

echo "=== [3] TinyHAR on sim_only ==="
NPZ=$SIM_NPZ python smoke_tinyhar.py || echo ">>> TINYHAR sim FAILED"
echo "=== [4] A&D on sim_only ==="
NPZ=$SIM_NPZ python smoke_and.py || echo ">>> A&D sim FAILED"

echo "=== [5] TinyHAR on real_plus_sim ==="
NPZ=$MIX_NPZ python smoke_tinyhar.py || echo ">>> TINYHAR mix FAILED"
echo "=== [6] A&D on real_plus_sim ==="
NPZ=$MIX_NPZ python smoke_and.py || echo ">>> A&D mix FAILED"

echo "=== SMOKE SIM DONE ==="
