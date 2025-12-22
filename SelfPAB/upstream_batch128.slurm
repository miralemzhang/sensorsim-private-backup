#!/bin/bash
#SBATCH --job-name=upstream_b128
#SBATCH --output=/scratch/besp/chuntungzhuang/logs/upstream_batch128_%j.out
#SBATCH --error=/scratch/besp/chuntungzhuang/logs/upstream_batch128_%j.err
#SBATCH --time=48:00:00
#SBATCH --partition=gpuA40x4
#SBATCH --gres=gpu:1
#SBATCH --mem=64G
#SBATCH --cpus-per-task=8
#SBATCH --account=besp-delta-gpu

echo "== SLURM =="
echo "JobID: $SLURM_JOB_ID  Node: $SLURM_NODELIST  GPUs: $SLURM_GPUS_ON_NODE"
echo "Start: $(date)"

echo "== ENV =="
module load miniforge3-python
source activate selfpab_h100

cd /scratch/besp/chuntungzhuang/SelfPAB_2
export PYTHONPATH="/scratch/besp/chuntungzhuang/SelfPAB_2:$PYTHONPATH"

# Disable wandb for now (no API key configured on compute nodes)
# To enable wandb: remove this line and run 'wandb login' on the login node
export WANDB_MODE=disabled

# Show environment info
python -c "import sys; print('Python:', sys.version)"
python -c "import torch; print('Torch:', torch.__version__, '| CUDA toolkit:', torch.version.cuda)"
python -c "import torch; print('CUDA available?', torch.cuda.is_available())"
python -c "import torch; print('CUDA devices:', torch.cuda.device_count())"
python -c "import torch; print('GPU 0:', torch.cuda.get_device_name(0), 'CC', torch.cuda.get_device_capability(0))" 2>/dev/null || true
nvidia-smi

# Verify parquet file
python -c "import pandas as pd; p='/scratch/besp/chuntungzhuang/NHANES_combined/65091/NHANES_65091_2000-01-05-18-50-00.parquet'; df=pd.read_parquet(p); print('Parquet OK:', p)"

# Run training with wandb enabled
python leoCode/run_upstream.py -p params/MonoSelfPAB_upstream_batch128/config.yml

echo "== DONE =="
echo "End: $(date)"
