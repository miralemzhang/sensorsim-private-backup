#!/bin/bash
#SBATCH --job-name=upstream_b32_res
#SBATCH --output=/scratch/besp/chuntungzhuang/logs/upstream_batch32_resumable_%j.out
#SBATCH --error=/scratch/besp/chuntungzhuang/logs/upstream_batch32_resumable_%j.err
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

# Show environment info
python -c "import sys; print('Python:', sys.version)"
python -c "import torch; print('Torch:', torch.__version__, '| CUDA toolkit:', torch.version.cuda)"
python -c "import torch; print('CUDA available?', torch.cuda.is_available())"
python -c "import torch; print('CUDA devices:', torch.cuda.device_count())"
python -c "import torch; print('GPU 0:', torch.cuda.get_device_name(0), 'CC', torch.cuda.get_device_capability(0))" 2>/dev/null || true
nvidia-smi

# Check for existing checkpoint
if [ -f "params/MonoSelfPAB_upstream_batch32_resumable/last.ckpt" ]; then
    echo "== RESUMING from existing checkpoint =="
else
    echo "== STARTING fresh training =="
fi

# Run training with resumable script (wandb enabled)
python leoCode/run_upstream_resumable.py -p params/MonoSelfPAB_upstream_batch32_resumable/config.yml

echo "== DONE =="
echo "End: $(date)"
