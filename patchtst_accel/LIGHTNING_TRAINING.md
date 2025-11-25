# PyTorch Lightning Training

## Quick Start

Test on single GPU:
```bash
cd /u/sarahhjiang/motion_benchmark/patchtst_accel
python model_lightning.py \
    --data_root "/scratch/besp/shared_data/NHANES/patient_data_final,/scratch/besp/shared_data/NHANES_v2/patient_data_final" \
    --split_csv "/u/sarahhjiang/motion_benchmark/nhanessplit.csv" \
    --batch_size 512 \
    --n_epochs 1 \
    --lr 0.0001 \
    --mask_ratio 0.4 \
    --num_workers 4 \
    --accelerator gpu \
    --devices 1 \
    --strategy auto \
    --precision 16-mixed
```

Submit full training on 4 GPUs:
```bash
cd /u/sarahhjiang/motion_benchmark
sbatch patchtst_pretrain_lightning.sh
```

## Key Features

- **Multi-GPU**: DDP strategy on 4× A40 GPUs
- **Mixed Precision**: 16-bit for faster training (~2x speedup)
- **Automatic Checkpointing**: Saves top 3 models by validation loss
- **Distributed Logging**: Synced metrics across GPUs
- **Gradient Clipping**: Prevents exploding gradients

## Expected Performance

- Single GPU (batch_size=512): ~7 hours/epoch
- 4 GPUs (batch_size=512×4=2048 effective): ~1.75 hours/epoch
- With mixed precision: ~1 hour/epoch (estimated)

## Training Parameters

- Batch size: 512 per GPU (2048 effective across 4 GPUs)
- Epochs: 100
- Learning rate: 1e-4
- Mask ratio: 40%
- Precision: 16-mixed (automatic mixed precision)
- Strategy: DDP (DistributedDataParallel)

## Model Checkpoint

Checkpoints saved to `checkpoints/` directory:
- Format: `patchtst-{epoch:02d}-{val_loss:.4f}.ckpt`
- Keeps top 3 models by validation loss
