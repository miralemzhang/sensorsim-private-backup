"""
Simple direct PyTorch training loop for PatchTST - bypasses Learner infrastructure
"""

import torch
import torch.nn as nn
from torch.optim import Adam
from pathlib import Path
import argparse
from tqdm import tqdm
import time

from dataloader import get_dataloaders
from src.models.patchTST_accel import PatchTST_Accel


def random_masking(x, mask_ratio):
    """
    Randomly mask patches
    x: [bs, num_patch, n_vars, patch_len]
    Returns masked input and mask tensor
    """
    bs, num_patch, n_vars, patch_len = x.shape
    
    # Generate random mask
    len_keep = int(num_patch * (1 - mask_ratio))
    noise = torch.rand(bs, num_patch, device=x.device)
    ids_shuffle = torch.argsort(noise, dim=1)
    ids_restore = torch.argsort(ids_shuffle, dim=1)
    
    # Generate binary mask: 0 is keep, 1 is remove
    mask = torch.ones([bs, num_patch], device=x.device)
    mask[:, :len_keep] = 0
    mask = torch.gather(mask, dim=1, index=ids_restore)
    
    # Mask the input
    x_masked = x.clone()
    x_masked[mask.bool().unsqueeze(-1).unsqueeze(-1).expand_as(x)] = 0
    
    return x_masked, mask.unsqueeze(-1).expand(-1, -1, n_vars)  # [bs, num_patch, n_vars]


def masked_mse_loss(pred, target, mask):
    """
    MSE loss only on masked patches
    pred, target: [bs, num_patch, n_vars, patch_len]
    mask: [bs, num_patch, n_vars] - 1 for masked, 0 for visible
    """
    loss = (pred - target) ** 2
    loss = loss.mean(dim=-1)  # Average over patch_len
    loss = (loss * mask).sum() / mask.sum()
    return loss


def train_epoch(model, dataloader, optimizer, device, mask_ratio):
    """Train for one epoch"""
    model.train()
    total_loss = 0
    num_batches = 0
    
    pbar = tqdm(dataloader, desc='Training')
    for batch_idx, (x, _) in enumerate(pbar):
        x = x.to(device)  # [bs, num_patch, n_vars, patch_len]
        
        # Mask input
        x_masked, mask = random_masking(x, mask_ratio)
        
        # Forward
        pred = model(x_masked)
        
        # Loss
        loss = masked_mse_loss(pred, x, mask)
        
        # Backward
        optimizer.zero_grad()
        loss.backward()
        optimizer.step()
        
        # Stats
        total_loss += loss.item()
        num_batches += 1
        
        pbar.set_postfix({'loss': f'{loss.item():.4f}', 'avg_loss': f'{total_loss/num_batches:.4f}'})
        
        # Limit batches for testing
        if batch_idx >= 100:  # Only 100 batches for quick test
            break
    
    return total_loss / num_batches


def validate(model, dataloader, device, mask_ratio, max_batches=50):
    """Validate"""
    model.eval()
    total_loss = 0
    num_batches = 0
    
    with torch.no_grad():
        for batch_idx, (x, _) in enumerate(dataloader):
            x = x.to(device)
            
            # Mask input
            x_masked, mask = random_masking(x, mask_ratio)
            
            # Forward
            pred = model(x_masked)
            
            # Loss
            loss = masked_mse_loss(pred, x, mask)
            
            total_loss += loss.item()
            num_batches += 1
            
            if batch_idx >= max_batches:
                break
    
    return total_loss / num_batches


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--data_root', type=str, required=True)
    parser.add_argument('--split_csv', type=str, required=True)
    parser.add_argument('--batch_size', type=int, default=16)
    parser.add_argument('--n_epochs', type=int, default=2)
    parser.add_argument('--lr', type=float, default=1e-4)
    parser.add_argument('--mask_ratio', type=float, default=0.4)
    parser.add_argument('--patch_len', type=int, default=40)
    parser.add_argument('--stride', type=int, default=40)
    parser.add_argument('--num_workers', type=int, default=0)
    args = parser.parse_args()
    
    print('='*80)
    print('Simple PatchTST Training (Direct PyTorch Loop)')
    print('='*80)
    print(f'Data root: {args.data_root}')
    print(f'Split CSV: {args.split_csv}')
    print(f'Batch size: {args.batch_size}, Epochs: {args.n_epochs}')
    print(f'Mask ratio: {args.mask_ratio}')
    print('='*80)
    
    # Device
    device = torch.device('cuda' if torch.cuda.is_available() else 'cpu')
    print(f'\nDevice: {device}')
    if torch.cuda.is_available():
        print(f'GPU: {torch.cuda.get_device_name(0)}')
    
    # Data
    print('\nCreating dataloaders...')
    train_loader, val_loader, train_ds, val_ds = get_dataloaders(
        manifest_csv=args.split_csv,
        data_root=args.data_root,
        patch_len=args.patch_len,
        stride=args.stride,
        batch_size=args.batch_size,
        num_workers=args.num_workers,
    )
    
    print(f'\nDataset sizes:')
    print(f'  Train: {len(train_ds):,} samples')
    print(f'  Val: {len(val_ds):,} samples')
    
    # Model
    print('\nCreating model...')
    model = PatchTST_Accel(
        c_in=3,
        target_dim=3,
        patch_len=args.patch_len,
        stride=args.stride,
        num_patch=30,  # (1200 - 40) / 40 + 1 = 30
        n_layers=3,
        n_heads=16,
        d_model=128,
        d_ff=256,
        dropout=0.2,
        head_dropout=0.2,
        head_type='pretrain',
    )
    model = model.to(device)
    print(f'Parameters: {sum(p.numel() for p in model.parameters()):,}')
    
    # Optimizer
    optimizer = Adam(model.parameters(), lr=args.lr)
    
    # Training loop
    print(f'\n{"="*80}')
    print(f'Starting training for {args.n_epochs} epochs')
    print(f'{"="*80}\n')
    
    for epoch in range(args.n_epochs):
        print(f'\nEpoch {epoch+1}/{args.n_epochs}')
        print('-' * 80)
        
        # Train
        train_loss = train_epoch(model, train_loader, optimizer, device, args.mask_ratio)
        print(f'Train Loss: {train_loss:.4f}')
        
        # Validate
        val_loss = validate(model, val_loader, device, args.mask_ratio)
        print(f'Val Loss: {val_loss:.4f}')
        
        # Cache stats
        train_stats = train_ds.get_cache_stats()
        print(f'\nCache Stats:')
        print(f'  Size: {train_stats["cache_size"]:,} files')
        print(f'  Hits: {train_stats["cache_hits"]:,}, Misses: {train_stats["cache_misses"]:,}')
        print(f'  Hit rate: {train_stats["hit_rate"]:.1%}')
    
    print('\n' + '='*80)
    print('Training completed!')
    print('='*80)


if __name__ == '__main__':
    main()
