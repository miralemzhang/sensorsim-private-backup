# SimCLR Accelerometer - Quick Reference

## Installation
```bash
cd /u/sarahhjiang/motion_benchmark
pip install -e simclr_accel
```

## Basic Training (Single GPU)
```bash
python simclr_accel/train.py \
    --data_root /path/to/data \
    --batch_size 128 \
    --max_epochs 100 \
    --devices 1
```

## Multi-GPU Training (8 GPUs via SLURM)
```bash
# Edit train_slurm.sh to set DATA_ROOT
sbatch simclr_accel/train_slurm.sh
```

## Test Model
```bash
python simclr_accel/example_inference.py \
    --mode test \
    --checkpoint checkpoints/simclr/last.ckpt
```

## Extract Features
```bash
python simclr_accel/example_inference.py \
    --mode extract \
    --checkpoint checkpoints/simclr/best.ckpt \
    --data_root /path/to/data \
    --output embeddings.pt
```

## Key Parameters

| Parameter | Default | Description |
|-----------|---------|-------------|
| `--batch_size` | 128 | Batch size per GPU |
| `--encoder_dim` | 256 | Encoder output dimension |
| `--proj_dim` | 128 | Projection head dimension |
| `--temperature` | 0.5 | NT-Xent temperature |
| `--lr` | 1e-3 | Learning rate |
| `--warmup_epochs` | 10 | Warmup epochs |
| `--max_epochs` | 100 | Total epochs |

## Data Format
- Files: `sample_XXXX.npy` or `sample_XXXX.pt`
- Shape: `(C, T)` or `(T, C)` - specify with `--input_format CT` or `TC`
- C = 3 (X, Y, Z channels)
- T = time steps (e.g., 1200 for 1 min at 20Hz)

## Directory Structure After Training
```
simclr_accel/
├── checkpoints/
│   └── simclr/
│       ├── last.ckpt
│       └── simclr-epoch=XXX-val_loss=Y.YYYY.ckpt
└── logs/
    ├── simclr_accel_JOBID.out
    └── simclr_accel_JOBID.err
```

## Common Issues

**Out of memory?**
- Reduce `--batch_size`
- Use `--precision 16-mixed`

**Slow data loading?**
- Increase `--num_workers`
- Use `--normalize dataset` to cache stats

**Need faster training?**
- Use multiple GPUs: `--devices 8 --strategy ddp`
- Enable mixed precision: `--precision 16-mixed`
