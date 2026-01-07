#!/bin/bash
#SBATCH --job-name=selfpab_eval
#SBATCH --account=besp-delta-gpu
#SBATCH --partition=gpuA100x4
#SBATCH --nodes=1
#SBATCH --ntasks=1
#SBATCH --cpus-per-task=8
#SBATCH --gres=gpu:1
#SBATCH --mem=64G
#SBATCH --time=04:00:00
#SBATCH --output=selfpab_eval_%j.out
#SBATCH --error=selfpab_eval_%j.err

# Change to working directory
cd /scratch/besp/chuntungzhuang/motion_benchmark

# Run the evaluation pipeline (finetune stage runs linear probe on all downstream datasets)
python -m ts_ssl.run \
  --config ts_ssl/config/default.yaml \
  --config ts_ssl/config/methods/selfpab_legacy.yaml \
  run.stage=finetune \
  run.ckpt_path=/scratch/besp/chuntungzhuang/SelfPAB_2/params/selfpab_final_4gpu_24workers/2025-12-31__23_30_01_278928.ckpt \
  data.window_sec=60 \
  data.hz=20 \
  data.axes=3 \
  eval_motion.linear_probe.epochs=20 \
  eval_motion.data_root=/scratch/besp/shared_data/MotionFM_full_data \
  trainer.accelerator=gpu \
  trainer.precision=32 \
  trainer.strategy=single_device \
  logging.wandb.enabled=false

echo "Evaluation complete!"
