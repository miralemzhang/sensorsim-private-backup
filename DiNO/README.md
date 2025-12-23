# DiNO Pipeline - Complete Standalone

## Overview
This directory contains a **complete standalone** DiNO (Self-Distillation with No Labels) pipeline for accelerometer data. All dependencies are local - no external MELP imports required!

## Structure
```
DiNO/
├── vit1d_cls.py                 # ViT backbone with CLS token support
├── augmentations.py             # Data augmentation (jitter, scale, masking, etc.)
├── base_pretrain_model.py       # Base Lightning module
├── base_pretrain_model_cls.py   # CLS token encoder wrapper
├── dino_model_cls.py            # Main DiNO model with teacher-student
├── dataloader.py                # Standalone dataloader (.npy/.pt/.parquet)
├── train.py                     # Training script
├── dino_pretrain.sh             # SLURM batch script
├── requirements.txt             # Python dependencies
└── dino_utils/
    ├── dino_clstoken_loss.py    # Global (CLS) representation loss
    ├── ibot_patch_loss.py       # Patch-level loss
    └── koleo_loss.py            # KoLeo regularization
```

## Setup

### 1. Install Dependencies
```bash
pip install -r requirements.txt
```

Key packages:
- `torch`, `pytorch-lightning` - Deep learning framework
- `timm`, `transformers` - Model utilities
- `cosine-annealing-warmup` - LR scheduler
- `pyyaml`, `wandb` - Configuration and logging

### 2. Update Data Paths
Edit `dino_pretrain.sh` and set your data paths:
```bash
TRAIN_DATA="/path/to/your/train_data.npy"
VAL_DATA="/path/to/your/val_data.npy"  # optional
```

### 3. Submit SLURM Job
```bash
sbatch dino_pretrain.sh
```

### Or Run Locally
```bash
python train.py \
    --train_data_path /path/to/train_data.npy \
    --batch_size 256 \
    --encoder_name vit_base \
    --devices 8 \
    --max_epochs 100
```

## Data Format
- **Input shape**: `(N, C, T)` where N=samples, C=channels, T=time
- **Supported formats**: .npy, .pt, .parquet
- **Normalization**: Min-max to [-4, 4] (matching MELP/PatchTST)

## Model Configuration
- **Encoders**: vit_tiny, vit_small, vit_middle, vit_base, vit_large, vit_xl
- **Default patch size**: 40 (time dimension)
- **Default embedding**: 768 for vit_base
- **Loss components**: DINO global + iBOT patch + KoLeo regularization

## Checkpoints
Saved to `./checkpoints/dino_<timestamp>/` with:
- Top 3 best models by train loss
- Last checkpoint
- Saved every epoch

## What Makes This Standalone?
✅ **Local ViT backbone** (`vit1d_cls.py`) - No external dependencies  
✅ **Local augmentation** (`augmentations.py`) - Comprehensive aug library  
✅ **Local dataloader** (`dataloader.py`) - Supports .npy/.pt/.parquet  
✅ **Self-contained losses** (`dino_utils/`) - All loss functions included  
✅ **Optional imports** - ipdb, einops are optional (graceful fallbacks)

Previously, DiNO depended on:
- ❌ `melp.backbone.vit1d_cls` → ✅ Now `vit1d_cls.py`
- ❌ `melp.models.simclr_aug_registry` → ✅ Now `augmentations.py`
- ❌ External MELP package → ✅ Fully self-contained

## Testing the Installation
```bash
cd /u/sarahhjiang/motion_benchmark/DiNO

# Quick test (no external packages needed)
python test_core.py

# Full test (requires pytorch-lightning, pyyaml)
python test_pipeline.py
```

Expected output from `test_core.py`:
```
✅ All core tests passed! DiNO pipeline is functional.
```

## Verified Working Components
✅ **ViT Backbone** - All 6 sizes (tiny/small/middle/base/large/xl)  
✅ **Augmentations** - Jitter, scale, time mask, channel dropout  
✅ **DINO Losses** - Global CLS loss, iBOT patch loss, KoLeo regularization  
✅ **Encoder Wrapper** - PSGModalityEncoderCLS with CLS token support  
✅ **End-to-end Flow** - Data → Augment → Encode → Loss computation

## Key Differences from MELP/PatchTST
1. **Teacher-student architecture**: EMA teacher network
2. **Multi-crop augmentation**: 2 global + N local crops
3. **Patch masking**: iBOT loss on masked patches
4. **Temperature scheduling**: Cosine warmup for teacher
5. **KoLeo regularization**: Uniform feature space distribution
