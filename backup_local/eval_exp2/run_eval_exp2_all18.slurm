#!/bin/bash
#SBATCH --account=bhmm-dtai-gh
#SBATCH --partition=ghx4
#SBATCH --job-name=eval18_exp2
#SBATCH --nodes=1
#SBATCH --ntasks=1
#SBATCH --gpus-per-node=1
#SBATCH --cpus-per-task=8
#SBATCH --mem=48G
#SBATCH --time=01:30:00
#SBATCH --output=/work/nvme/besp/miralemzhang/eval_exp2/logs/eval18_exp2_%j.out

# run from the train dir (reads ckpts + official data; only prints to stdout ->
# the nvme log above, so /projects quota is never touched)
cd /projects/besp/miralemzhang/hml3d_proto/train
module load python/miniforge3_pytorch/2.12.0 2>/dev/null
export PYTHONPATH="/u/miralemzhang/.local/lib/python3.12/site-packages:${PYTHONPATH:-}"

# full UniMTS 18-dataset zero-shot (same order/loader/UNI2OURS mapping as exp1 eval)
DATASETS="Opp_g UCIHAR MotionSense w-HAR Shoaib har70plus realworld TNDA-HAR PAMAP USCHAD Mhealth Harth ut-complex Wharf WISDM DSADS UTD-MHAD MMAct"

# exp2 trained accel-only (gyro=0). A=hml_exp2_d1 (val_mode=step),
# B=hml_exp2_d1_ev (val_mode=epoch full-val). 5 best_* selections each.
python evaluate_via_official_22lk.py \
  --datasets $DATASETS \
  --tags hml_exp2_d1 hml_exp2_d1_ev \
  --which best_map best_auroc best_r1 best_r10 best_loss \
  --gyro 0 --padding_size 200
