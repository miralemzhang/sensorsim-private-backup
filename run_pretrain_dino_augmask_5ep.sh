#!/bin/bash
#SBATCH --job-name=nhanes_dino_augmask
#SBATCH --output=/u/zongzhex/motion_benchmark_downstream/logs/dino_augmask_5ep_%j.out
#SBATCH --time=48:00:00
#SBATCH --mem=400G
#SBATCH --cpus-per-task=36
#SBATCH --partition=ghx4
#SBATCH --account=besp-dtai-gh
### GPU options ###
#SBATCH --gpus-per-node=4
#SBATCH --gpu-bind=none

set -euo pipefail
trap 'echo "Job terminated at $(date)"; exit 1' ERR SIGINT SIGTERM

echo "========== NHANES DINO Pretraining (AugMask, 5 epochs) =========="
date

eval "$(conda shell.bash hook)"
conda activate motion

export WANDB_API_KEY=d32b948851210bb5bfc6eb68f9225efcb6edb5ec

cd "${SLURM_SUBMIT_DIR:-/u/zongzhex/motion_benchmark_downstream}"
mkdir -p logs

export PYTHONPATH="$(pwd):${PYTHONPATH:-}"
echo "PYTHONPATH set to: $PYTHONPATH"

python -c "import torch; print('CUDA available:', torch.cuda.is_available()); print('GPU count:', torch.cuda.device_count())"

echo "Starting DINO pretraining with stronger random masking augmentation..."
export PYTORCH_CUDA_ALLOC_CONF=expandable_segments:True
export TORCH_NCCL_HEARTBEAT_TIMEOUT_SEC=7200
export NCCL_IB_DISABLE=1
export NCCL_P2P_LEVEL=NVL
export NCCL_NET=Socket

python -m ts_ssl.run \
    --config ts_ssl/config/default.yaml \
    --config ts_ssl/config/methods/dino.yaml \
    --config ts_ssl/config/presets/small.yaml \
    run.stage=pretrain \
    trainer.max_epochs=5 \
    trainer.precision=bf16-mixed \
    trainer.limit_val_batches=0 \
    data.num_workers=8 \
    data.split_csv=/u/zongzhex/motion_benchmark_downstream/nhanessplit.csv \
    checkpointing.root_dir=/work/hdd/bgbj/zongzhex/motion_benchmark_downstream/outputs \
    checkpointing.run_name=dino_augmask__small__vit_tiny__win30__hz20__ax3__seed42 \
    checkpointing.every_n_train_steps=5000 \
    checkpointing.every_n_epochs=null \
    logging.wandb.name=dino_augmask__small__vit_tiny__win30__hz20__ax3__seed42

echo "Training job completed successfully at $(date)."
