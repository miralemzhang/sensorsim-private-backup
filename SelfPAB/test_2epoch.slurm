#!/bin/bash
#SBATCH --job-name=nhanes_v2_test
#SBATCH --output=logs/test_2epoch_%j.out
#SBATCH --error=logs/test_2epoch_%j.err
#SBATCH --time=04:00:00
#SBATCH --partition=gpu
#SBATCH --gres=gpu:1
#SBATCH --mem=32G
#SBATCH --cpus-per-task=8

echo "=========================================="
echo "Testing NHANES v1+v2 combined dataset"
echo "2-epoch training run to verify split CSV"
echo "=========================================="
echo ""
echo "Job ID: $SLURM_JOB_ID"
echo "Node: $SLURM_NODELIST"
echo "Start time: $(date)"
echo ""

# Load environment
module load miniforge3-python
source activate selfpab_h100

# Change to project directory
cd /scratch/besp/chuntungzhuang/SelfPAB_2

# Run training
python leoCode/run_upstream.py params/MonoSelfPAB_upstream/config_test_2epoch.yml

echo ""
echo "End time: $(date)"
echo "=========================================="
