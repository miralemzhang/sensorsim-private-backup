# SimCLR Accelerometer Pretraining

Standalone self-supervised learning pipeline for accelerometer time-series using SimCLR contrastive learning with PyTorch Lightning.

## Features

- **Clean, standalone implementation** - No dependencies on MELP or PatchTST codebases
- **SimCLR contrastive learning** - NT-Xent loss with temperature scaling
- **Time-series augmentations** - Channel masking, timestamp masking, scaling, etc.
- **PyTorch Lightning** - Easy multi-GPU training with DDP
- **Flexible data loading** - Supports `.npy` and `.pt` files with various formats

## Installation

```bash
cd /u/sarahhjiang/motion_benchmark
pip install -e simclr_accel
```

Required dependencies:
```bash
pip install torch pytorch-lightning wandb omegaconf
```

## Data Format

The dataset should contain preprocessed accelerometer time-series files:

```
data_root/
    sample_0001.npy  # shape: (C, T) or (T, C)
    sample_0002.npy
    sample_0003.npy
    ...
```

- **C**: Number of channels (typically 3 for X, Y, Z axes)
- **T**: Time steps (e.g., 1200 samples at 20Hz = 1 minute)
- Supported formats: `.npy` (NumPy) or `.pt` (PyTorch)

Each file should contain a single time-series sample as a float array.

## Quick Start

### Basic Training

```bash
cd /u/sarahhjiang/motion_benchmark

python simclr_accel/train.py \
    --data_root /path/to/data \
    --batch_size 128 \
    --max_epochs 100 \
    --lr 1e-3 \
    --devices 1
```

### Multi-GPU Training

```bash
python simclr_accel/train.py \
    --data_root /path/to/data \
    --batch_size 128 \
    --max_epochs 100 \
    --lr 1e-3 \
    --devices 4 \
    --strategy ddp \
    --precision 16-mixed
```

### Full Configuration Example

```bash
python simclr_accel/train.py \
    --data_root /scratch/besp/shared_data/NHANES/processed \
    --file_extension .npy \
    --normalize sample \
    --input_format CT \
    --batch_size 256 \
    --val_split 0.1 \
    --num_workers 8 \
    --encoder_dim 256 \
    --proj_dim 128 \
    --temperature 0.5 \
    --aug_channel_mask_prob 0.3 \
    --aug_timestamp_mask_prob 0.5 \
    --lr 1e-3 \
    --weight_decay 1e-4 \
    --warmup_epochs 10 \
    --max_epochs 100 \
    --devices 8 \
    --strategy ddp \
    --precision 16-mixed \
    --checkpoint_dir ./checkpoints/simclr_run1 \
    --wandb_project simclr_accel \
    --wandb_name run_256d_128proj \
    --log_stats
```

## Key Arguments

### Data
- `--data_root`: Path to directory with data files **(required)**
- `--file_extension`: File type (`.npy` or `.pt`, default: `.npy`)
- `--normalize`: Normalization (`dataset`, `sample`, or `none`)
- `--input_format`: Shape format (`CT` for (C,T) or `TC` for (T,C))
- `--batch_size`: Batch size (default: 128)
- `--val_split`: Validation split fraction (default: 0.1)

### Model
- `--encoder_dim`: Encoder output dimension (default: 256)
- `--proj_dim`: Projection head dimension (default: 128)
- `--temperature`: NT-Xent temperature (default: 0.5)

### Augmentation
- `--aug_channel_mask_prob`: Channel masking probability (default: 0.3)
- `--aug_timestamp_mask_prob`: Timestamp masking probability (default: 0.5)

### Training
- `--lr`: Learning rate (default: 1e-3)
- `--weight_decay`: Weight decay (default: 1e-4)
- `--warmup_epochs`: Linear warmup epochs (default: 10)
- `--max_epochs`: Total training epochs (default: 100)
- `--devices`: Number of GPUs (default: 1)
- `--strategy`: Training strategy (`auto`, `ddp`, etc.)
- `--precision`: Training precision (`32`, `16-mixed`, `bf16-mixed`)

## Project Structure

```
simclr_accel/
├── __init__.py
├── data/
│   ├── __init__.py
│   ├── dataset.py          # AccelDataset class
│   └── datamodule.py       # SimCLRDataModule
├── models/
│   ├── __init__.py
│   ├── projection.py       # Projection head
│   └── simclr_module.py    # SimCLR Lightning module
├── utils/
│   ├── __init__.py
│   └── loss.py             # NT-Xent loss
├── train.py                # Training script
└── README.md
```

## Normalization Options

### Per-sample normalization (recommended for pretraining)
```bash
--normalize sample
```
Each sample is independently z-score normalized per channel.

### Dataset-level normalization
```bash
--normalize dataset
```
All samples normalized using dataset mean/std (computed once and cached).

### No normalization
```bash
--normalize none
```

## Output

### Checkpoints
Saved to `--checkpoint_dir` (default: `./checkpoints/simclr`):
- `simclr-epoch=XXX-val_loss=Y.YYYY.ckpt` - Best models
- `last.ckpt` - Most recent checkpoint

### Logs
Tracked in Weights & Biases:
- `train/loss` - Training NT-Xent loss
- `val/loss` - Validation NT-Xent loss
- `train/pos_sim` - Mean positive pair similarity (if `--log_stats`)
- `train/neg_sim` - Mean negative pair similarity (if `--log_stats`)
- Learning rate schedule

## Loading Pretrained Encoder

```python
from simclr_accel.models import SimCLRModule

# Load checkpoint
model = SimCLRModule.load_from_checkpoint('path/to/checkpoint.ckpt')

# Extract encoder for downstream tasks
encoder = model.encoder
encoder.eval()

# Use for inference
with torch.no_grad():
    x = torch.randn(1, 3, 1200)  # (B, C, T)
    embeddings = encoder(x)  # (B, encoder_dim)
```

## Advanced Usage

### Custom Augmentations
Modify `SimCLR/simclr_aug_registry.py` to add new augmentation policies.

### Custom Encoder Architecture
Replace `PSGModalityEncoderCLS` with your own encoder in `train.py`.

### Resume from Checkpoint
```bash
python simclr_accel/train.py \
    --data_root /path/to/data \
    --checkpoint_dir ./checkpoints/simclr_run1 \
    # Trainer will auto-resume from last.ckpt
```

## Troubleshooting

### Out of Memory
- Reduce `--batch_size`
- Use `--precision 16-mixed`
- Reduce `--encoder_dim`

### Slow Data Loading
- Increase `--num_workers`
- Use dataset normalization to cache statistics
- Consider preprocessing data to PyTorch tensors (`.pt`)

### No Validation Data
If `val_split=0.0`, validation will be skipped automatically.

## Citation

If you use this code, please cite the SimCLR paper:
```
@inproceedings{chen2020simple,
  title={A simple framework for contrastive learning of visual representations},
  author={Chen, Ting and Kornblith, Simon and Norouzi, Mohammad and Hinton, Geoffrey},
  booktitle={International conference on machine learning},
  pages={1597--1607},
  year={2020},
  organization={PMLR}
}
```

## License

MIT License - See parent repository for details.
