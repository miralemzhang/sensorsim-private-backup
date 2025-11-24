"""
Pretrain PatchTST on NHANES 3D accelerometer data using masked reconstruction
"""

import numpy as np
import pandas as pd
import os
import torch
from torch import nn
from pathlib import Path

from src.models.patchTST_accel import PatchTST_Accel
from src.learner import Learner
from src.callback.tracking import *
from src.callback.patch_mask import random_masking
from src.callback.core import Callback
from src.metrics import *
# from src.basics import set_device  # Commented out - causes NVML issues on SLURM nodes
from dataloader_simple import get_dataloaders

import argparse


# Custom callback for masking already-patched data
class PrePatchedMaskCB(Callback):
    """
    Masking callback for data that is already patched by the dataloader.
    Unlike PatchMaskCB, this doesn't try to patch the data again.
    """
    def __init__(self, mask_ratio):
        self.mask_ratio = mask_ratio

    def before_fit(self):
        # Override the loss function with masked loss
        self.learner.loss_func = self._loss

    def before_forward(self):
        """
        xb is already patched: [bs x num_patch x n_vars x patch_len]
        Apply random masking to patches
        """
        xb_patch = self.xb  # Already patched by dataloader
        xb_mask, _, self.mask, _ = random_masking(xb_patch, self.mask_ratio)
        self.mask = self.mask.bool()    # mask: [bs x num_patch x n_vars]
        self.learner.xb = xb_mask       # masked patches
        self.learner.yb = xb_patch      # original patches (target)

    def _loss(self, preds, target):
        """
        Masked MSE loss - only compute loss on masked patches
        preds:   [bs x num_patch x n_vars x patch_len]
        targets: [bs x num_patch x n_vars x patch_len]
        """
        loss = (preds - target) ** 2
        loss = loss.mean(dim=-1)  # Average over patch_len: [bs x num_patch x n_vars]
        loss = (loss * self.mask).sum() / self.mask.sum()  # Only masked patches
        return loss

parser = argparse.ArgumentParser(description='Pretrain PatchTST on NHANES 3D Accelerometer Data')

# Dataset and dataloader
parser.add_argument('--data_root', type=str, 
                   default='/projects/besp/shared_data/NHANES/patient_data_final',
                   help='root directory containing patient subdirectories')
parser.add_argument('--split_csv', type=str, 
                   default='/u/sarahhjiang/nhanessplit.csv',
                   help='CSV file with patient_id and split columns')
parser.add_argument('--context_points', type=int, default=1200, 
                   help='sequence length (1 min at 20Hz = 1200)')
parser.add_argument('--min_files_per_sequence', type=int, default=10,
                   help='minimum number of 1-min files to form a sequence (10 = 10 minutes)')
parser.add_argument('--batch_size', type=int, default=64, help='batch size')
parser.add_argument('--num_workers', type=int, default=8, help='number of workers for DataLoader')
parser.add_argument('--scaler', type=str, default='standard', 
                   help='scale the input data: standard or minmax')

# Patch configuration
parser.add_argument('--patch_len', type=int, default=40, 
                   help='patch length (~2 sec at 20Hz)')
parser.add_argument('--stride', type=int, default=40, 
                   help='stride between patches (same as patch_len for non-overlapping)')

# Model architecture
parser.add_argument('--n_layers', type=int, default=3, 
                   help='number of Transformer layers')
parser.add_argument('--n_heads', type=int, default=16, 
                   help='number of Transformer heads')
parser.add_argument('--d_model', type=int, default=128, 
                   help='Transformer d_model (embedding dimension)')
parser.add_argument('--d_ff', type=int, default=256, 
                   help='Transformer MLP dimension')
parser.add_argument('--dropout', type=float, default=0.2, 
                   help='Transformer dropout')
parser.add_argument('--head_dropout', type=float, default=0.2, 
                   help='head dropout')

# Pretrain masking strategy
parser.add_argument('--mask_ratio', type=float, default=0.4, 
                   help='ratio of patches to mask (40% is typical)')

# Optimization
parser.add_argument('--n_epochs', type=int, default=100, 
                   help='number of pre-training epochs')
parser.add_argument('--lr', type=float, default=1e-4, 
                   help='learning rate')
parser.add_argument('--find_lr', action='store_true', 
                   help='run learning rate finder')

# Saving
parser.add_argument('--model_id', type=str, default='nhanes_pretrained_v1', 
                   help='identifier for saved model')
parser.add_argument('--save_dir', type=str, default='saved_models/nhanes/', 
                   help='directory to save models')

# GPU
parser.add_argument('--gpu', type=int, default=0, help='GPU device id')

# Wandb
parser.add_argument('--use_wandb', action='store_true', help='use Weights & Biases for logging')
parser.add_argument('--wandb_project', type=str, default='patchtst-nhanes-pretrain', 
                   help='W&B project name')
parser.add_argument('--wandb_entity', type=str, default=None, help='W&B entity/team name')

args = parser.parse_args()

# Create save directory
args.save_path = Path(args.save_dir)
args.save_path.mkdir(parents=True, exist_ok=True)

# Full model name
args.save_model_name = (
    f"{args.model_id}_cw{args.context_points}_minfiles{args.min_files_per_sequence}_"
    f"patch{args.patch_len}_stride{args.stride}_epochs{args.n_epochs}_mask{args.mask_ratio}"
)

print('='*80)
print('Pretraining PatchTST on NHANES 3D Accelerometer Data')
print('='*80)
print(f'Data root: {args.data_root}')
print(f'Split CSV: {args.split_csv}')
print(f'Context points: {args.context_points} ({args.context_points/20:.1f} seconds at 20Hz)')
print(f'Min files per sequence: {args.min_files_per_sequence} ({args.min_files_per_sequence} minutes)')
print(f'Patch length: {args.patch_len}, Stride: {args.stride}')
print(f'Mask ratio: {args.mask_ratio}')
print(f'Batch size: {args.batch_size}, Epochs: {args.n_epochs}')
print(f'Model: {args.n_layers} layers, {args.n_heads} heads, d_model={args.d_model}')
print(f'Save path: {args.save_path / args.save_model_name}')
print('='*80)

# Set device - use CUDA_VISIBLE_DEVICES set by SLURM instead of set_device()
device = torch.device(f'cuda:{args.gpu}' if torch.cuda.is_available() else 'cpu')
print(f'Using device: {device}')
if torch.cuda.is_available():
    print(f'GPU: {torch.cuda.get_device_name(args.gpu)}')


def get_model(args):
    """
    Create PatchTST model for 3D accelerometer data
    """
    # Calculate number of patches
    num_patch = (args.context_points - args.patch_len) // args.stride + 1
    
    model = PatchTST_Accel(
        c_in=3,  # 3 accelerometer channels (x, y, z)
        target_dim=3,  # Reconstruct 3 channels
        patch_len=args.patch_len,
        stride=args.stride,
        num_patch=num_patch,
        n_layers=args.n_layers,
        n_heads=args.n_heads,
        d_model=args.d_model,
        shared_embedding=True,
        d_ff=args.d_ff,
        dropout=args.dropout,
        head_dropout=args.head_dropout,
        act='gelu',
        head_type='pretrain',  # Use pretrain head for reconstruction
    )
    
    return model


def get_loss():
    """MSE loss for reconstruction"""
    return nn.MSELoss()


def main():
    # Initialize wandb if requested
    if args.use_wandb:
        import wandb
        wandb.init(
            project=args.wandb_project,
            entity=args.wandb_entity,
            name=args.save_model_name,
            config=vars(args)
        )
    
    # Create data loaders
    print("\nLoading data...")
    train_loader, val_loader, train_ds, val_ds = get_dataloaders(
        manifest_csv=args.split_csv,
        data_root=args.data_root,
        window_size=args.context_points,
        patch_len=args.patch_len,
        stride=args.stride,
        batch_size=args.batch_size,
        num_workers=args.num_workers,
    )
    
    print(f"\nTrain windows: {len(train_ds):,}, Val windows: {len(val_ds):,}")
    print(f"Train batches: {len(train_loader)}, Val batches: {len(val_loader)}")
    
    # Create model
    print("\nInitializing model...")
    model = get_model(args)
    print(f"Model parameters: {sum(p.numel() for p in model.parameters()):,}")
    
    # Loss function
    loss_func = get_loss()
    
    # Callbacks
    callbacks = [
        # Masking callback for pretraining (data is already patched by dataloader)
        PrePatchedMaskCB(mask_ratio=args.mask_ratio),
        # Tracking callbacks
        SaveModelCB(fname=args.save_model_name, path=str(args.save_path), monitor='train_loss'),
    ]
    
    # WandB logging is handled directly via wandb.init() and wandb.log() in the training loop
    # No callback needed
    
    # Create DataLoaders wrapper (Learner expects dls.train and dls.valid)
    class DataLoaders:
        def __init__(self, train, valid):
            self.train = train
            self.valid = valid
    
    dls = DataLoaders(train_loader, val_loader)
    
    # Create learner
    learn = Learner(
        dls,
        model,
        loss_func=loss_func,
        lr=args.lr,
        cbs=callbacks,
    )
    
    # Find optimal learning rate if requested
    if args.find_lr:
        print("\nFinding optimal learning rate...")
        learn.lr_find()
        return
    
    # Train
    print(f"\nStarting training for {args.n_epochs} epochs...")
    learn.fit(args.n_epochs)
    
    # Print cache statistics
    print("\nFile cache statistics:")
    train_stats = dls.train_dataset.get_cache_stats()
    print(f"  Train dataset:")
    print(f"    Cache size: {train_stats['cache_size']} files")
    print(f"    Cache hits: {train_stats['cache_hits']:,}")
    print(f"    Cache misses: {train_stats['cache_misses']:,}")
    print(f"    Hit rate: {train_stats['hit_rate']:.1%}")
    
    # Save final model
    final_path = args.save_path / f"{args.save_model_name}_final.pth"
    torch.save({
        'model_state_dict': model.state_dict(),
        'args': vars(args),
    }, final_path)
    print(f"\nFinal model saved to {final_path}")
    
    if args.use_wandb:
        wandb.finish()
    
    print("\nPretraining completed!")


if __name__ == '__main__':
    main()
