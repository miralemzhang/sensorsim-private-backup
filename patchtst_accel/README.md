# PatchTST Accelerometer Pretraining

Minimal setup for pretraining PatchTST on NHANES accelerometer data using Masked Autoencoding (MAE).

## File Structure

```
patchtst_accel/
├── nhanes_pretrain.sh                  # SLURM job submission script
├── model.py                            # Main training script (PrePatchedMaskCB + training loop)
├── dataloader.py                       # NHANES data loader with file caching
└── src/                                # PatchTST framework
    ├── learner.py                      # Training loop wrapper
    ├── metrics.py                      # Evaluation metrics
    ├── callback/                       # Training callbacks
    │   ├── core.py                     # Callback base class
    │   ├── tracking.py                 # SaveModelCB, etc.
    │   └── patch_mask.py               # random_masking function
    └── models/                         # Model architecture
        ├── patchTST_accel.py          # Accelerometer-specific PatchTST
        └── layers/                     # Transformer components
            ├── attention.py            # Multi-head attention
            ├── basics.py               # Transformer encoder layer
            ├── pos_encoding.py         # Positional embeddings
            └── revin.py                # Reversible normalization
```

## How to Run

1. **Submit job**:
   ```bash
   cd /u/sarahhjiang/motion_benchmark/patchtst_accel
   sbatch nhanes_pretrain.sh
   ```

2. **Monitor progress**:
   ```bash
   tail -f /u/sarahhjiang/logs/patchtst_pretrain_<JOBID>.out
   ```

## Key Files

### **model.py**
Main training script containing:
- `PrePatchedMaskCB`: Custom callback for masking pre-patched data
- Training configuration and argument parsing
- Model initialization and training loop
- Handles Masked Autoencoding (MAE) for self-supervised learning

### **dataloader.py**
NHANES dataset implementation:
- `NHANESPretrainDataModule`: PyTorch Lightning-style data module
- `NHANESAccelDataset`: Custom dataset with file caching (500k file limit)
- Loads 1-min windows from 10-min parquet files
- Handles multiple data roots and patient-level splitting

### **nhanes_pretrain.sh**
SLURM configuration:
- 1 GPU (A100), 16 CPUs, 128GB RAM
- Batch size: 512
- Context: 1200 points (1 min at 20Hz)
- MIN_FILES: 10 (loads 10 consecutive 1-min files = 10 min context)

## Dependencies

All dependencies are in the `melp_env` conda environment:
- PyTorch
- pandas, numpy, pyarrow
- scikit-learn
- wandb (optional)

## Architecture

- **Model**: PatchTST with 432k parameters
  - 3 Transformer layers, 16 heads, 128 d_model
  - Patch length: 40 samples (~2 sec)
  - 30 patches per 1-min window
  
- **Self-Supervised Learning**: Masked Autoencoding (MAE)
  - Mask 40% of patches randomly
  - Reconstruct masked patches from visible context
  - MSE loss on masked patches only
