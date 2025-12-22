#!/bin/bash
#SBATCH --job-name=nhanes_v2_test
#SBATCH --partition=gpuA40x4
#SBATCH --gres=gpu:a40:1
#SBATCH --cpus-per-task=8
#SBATCH --mem=64G
#SBATCH --time=04:00:00
#SBATCH --account=besp-delta-gpu
#SBATCH --output=/scratch/besp/chuntungzhuang/logs/test_2epoch_%j.out
#SBATCH --error=/scratch/besp/chuntungzhuang/logs/test_2epoch_%j.err

set -x  # echo commands for debugging

echo "=========================================="
echo "Testing NHANES v1+v2 combined dataset"
echo "2-epoch training run to verify split CSV"
echo "=========================================="

# --- conda env ---
if [ -f "$HOME/.conda/etc/profile.d/conda.sh" ]; then
  source "$HOME/.conda/etc/profile.d/conda.sh"
elif [ -f "/sw/external/python/anaconda3/etc/profile.d/conda.sh" ]; then
  source "/sw/external/python/anaconda3/etc/profile.d/conda.sh"
fi
conda activate selfpab_h100

# repo path + pythonpath
cd /scratch/besp/chuntungzhuang/SelfPAB_2
export PYTHONPATH="/scratch/besp/chuntungzhuang/SelfPAB_2:${PYTHONPATH:-}"

echo "== SLURM =="
echo "JobID: $SLURM_JOB_ID  Node: $SLURM_NODELIST  GPUs: $SLURM_GPUS_ON_NODE"
echo "Start: $(date)"

echo "== ENV =="
python - <<'PY'
import sys, torch
print("Python:", sys.version)
print("Torch:", torch.__version__, "| CUDA toolkit:", torch.version.cuda)
print("CUDA available?", torch.cuda.is_available())
print("CUDA devices:", torch.cuda.device_count())
if torch.cuda.is_available():
    print("GPU 0:", torch.cuda.get_device_name(0), "CC", torch.cuda.get_device_capability(0))
    torch.set_float32_matmul_precision('medium')
PY
nvidia-smi

# quick parquet engine check (avoids the late crash you saw)
python - <<'PY'
import pyarrow, pandas as pd, glob, os
root="/scratch/besp/chuntungzhuang/NHANES_combined"
p = next(iter(glob.iglob(os.path.join(root,"**","*.parquet"), recursive=True)))
pd.read_parquet(p, columns=["X","Y","Z"])
print("Parquet OK:", p)
PY

# --- Train (use srun so Lightning recognizes SLURM) ---
srun python upstream.py \
  --params_path params/MonoSelfPAB_upstream/config_test_2epoch.yml \
  --dataset_path /scratch/besp/chuntungzhuang/NHANES_combined

echo ""
echo "End time: $(date)"
echo "=========================================="
