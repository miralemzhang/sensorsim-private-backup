"""
PyTorch Lightning version for multi-GPU training
"""

import torch
import torch.nn as nn
from torch.optim import Adam
from torch.optim.lr_scheduler import LinearLR, SequentialLR, CosineAnnealingLR
import pytorch_lightning as pl
from pytorch_lightning.callbacks import ModelCheckpoint, LearningRateMonitor
from pytorch_lightning.loggers import WandbLogger
import argparse

from datamodule_lightning import NHANESDataModule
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


class PatchTSTLightning(pl.LightningModule):
    def __init__(self, args):
        super().__init__()
        self.save_hyperparameters(args)
        self.args = args
        
        # Model
        self.model = PatchTST_Accel(
            c_in=3,
            target_dim=3,
            patch_len=args.patch_len,
            stride=args.stride,
            num_patch=60,  # (1200 - 20) / 20 + 1 = 60
            n_layers=3,
            n_heads=16,
            d_model=128,
            d_ff=256,
            dropout=0.2,
            head_dropout=0.2,
            head_type='pretrain',
        )
    
    def on_train_epoch_start(self):
        """Update sampler epoch for proper shuffling in DDP"""
        # Access the dataloader's sampler and update epoch
        train_dataloader = self.trainer.train_dataloader
        if train_dataloader and hasattr(train_dataloader, 'sampler'):
            sampler = train_dataloader.sampler
            if hasattr(sampler, 'set_epoch'):
                sampler.set_epoch(self.current_epoch)
        
    def forward(self, x):
        return self.model(x)
    
    def training_step(self, batch, batch_idx):
        x, _ = batch  # Both x and y are the same for MAE
        
        # Mask input
        x_masked, mask = random_masking(x, self.args.mask_ratio)
        
        # Forward
        pred = self(x_masked)
        
        # Loss
        loss = masked_mse_loss(pred, x, mask)
        
        # Log
        self.log('train_loss', loss, prog_bar=True, sync_dist=True)
        
        return loss
    
    def validation_step(self, batch, batch_idx):
        x, _ = batch
        
        # Mask input
        x_masked, mask = random_masking(x, self.args.mask_ratio)
        
        # Forward
        pred = self(x_masked)
        
        # Loss
        loss = masked_mse_loss(pred, x, mask)
        
        # Log
        self.log('val_loss', loss, prog_bar=True, sync_dist=True)
        
        return loss
    
    def configure_optimizers(self):
        optimizer = Adam(self.parameters(), lr=self.args.lr, weight_decay=0.01, betas=(0.9, 0.95))
        
        # Get steps per epoch from trainer if available, otherwise estimate
        if hasattr(self.trainer, 'estimated_stepping_batches'):
            total_steps = self.trainer.estimated_stepping_batches
            steps_per_epoch = total_steps // self.args.n_epochs
        else:
            # Fallback: estimate based on data
            # steps_per_epoch = 65000  # approximate for 4 GPUs
            steps_per_epoch = 32500  # approximate for 8 GPUs (half of 4 GPU estimate)
            total_steps = self.args.n_epochs * steps_per_epoch
        
        warmup_steps = self.args.warmup_epochs * steps_per_epoch
        
        if warmup_steps > 0:
            # Linear warmup followed by cosine annealing
            warmup_scheduler = LinearLR(
                optimizer,
                start_factor=0.01,  # Start at 1% of lr
                end_factor=1.0,     # Reach full lr
                total_iters=warmup_steps
            )
            cosine_scheduler = CosineAnnealingLR(
                optimizer,
                T_max=total_steps - warmup_steps,
                eta_min=self.args.lr * 0.01,  # End at 1% of initial LR
            )
            scheduler = SequentialLR(
                optimizer,
                schedulers=[warmup_scheduler, cosine_scheduler],
                milestones=[warmup_steps]
            )
        else:
            # Just cosine annealing, no warmup
            scheduler = CosineAnnealingLR(
                optimizer,
                T_max=total_steps,
                eta_min=self.args.lr * 0.01,
            )
        
        return {
            "optimizer": optimizer,
            "lr_scheduler": {
                "scheduler": scheduler,
                "interval": "step",
                "frequency": 1,
            },
        }


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--data_root', type=str, required=True)
    parser.add_argument('--split_csv', type=str, required=True)
    parser.add_argument('--batch_size', type=int, default=512)
    parser.add_argument('--n_epochs', type=int, default=100)
    parser.add_argument('--lr', type=float, default=1e-3, help='Peak learning rate after warmup')
    parser.add_argument('--warmup_epochs', type=int, default=5, help='Number of warmup epochs')
    parser.add_argument('--mask_ratio', type=float, default=0.4)
    parser.add_argument('--patch_len', type=int, default=20)
    parser.add_argument('--stride', type=int, default=20)
    parser.add_argument('--num_workers', type=int, default=4)
    
    # Lightning specific
    parser.add_argument('--accelerator', type=str, default='gpu')
    parser.add_argument('--devices', type=int, default=4, help='Number of GPUs')
    parser.add_argument('--strategy', type=str, default='ddp', help='Training strategy (ddp for multi-GPU)')
    parser.add_argument('--precision', type=str, default='16-mixed', help='16-mixed for faster training')
    parser.add_argument('--wandb_project', type=str, default='nhanes_patchtst_pretrain', help='W&B project name')
    parser.add_argument('--wandb_name', type=str, default=None, help='W&B run name')
    
    args = parser.parse_args()
    
    print('='*80)
    print('PatchTST Training with PyTorch Lightning')
    print('='*80)
    print(f'Data root: {args.data_root}')
    print(f'Batch size: {args.batch_size} per GPU × {args.devices} GPUs = {args.batch_size * args.devices} effective')
    print(f'Epochs: {args.n_epochs}')
    print(f'Precision: {args.precision}')
    print('='*80)
    
    # DataModule - Lightning will call setup() after DDP initialization
    print('\nCreating data module...')
    datamodule = NHANESDataModule(
        manifest_csv=args.split_csv,
        data_root=args.data_root,
        patch_len=args.patch_len,
        stride=args.stride,
        batch_size=args.batch_size,
        num_workers=args.num_workers,
    )
    
    # Model
    model = PatchTSTLightning(args)
    print(f'\nModel parameters: {sum(p.numel() for p in model.parameters()):,}')
    
    # Callbacks
    checkpoint_callback = ModelCheckpoint(
        dirpath='checkpoints',
        filename='patchtst-{epoch:02d}-{val_loss:.4f}',
        every_n_epochs=1,
        save_top_k=-1,
        monitor='val_loss',
        mode='min',
    )
    
    lr_monitor = LearningRateMonitor(logging_interval='step')
    
    # Wandb logger
    wandb_logger = WandbLogger(
        project=args.wandb_project,
        name=args.wandb_name,
        log_model=True,
    )
    
    # Trainer
    # use_distributed_sampler=False because we're providing our own DistributedPatientShuffleSampler
    trainer = pl.Trainer(
        accelerator=args.accelerator,
        devices=args.devices,
        strategy=args.strategy,
        precision=args.precision,
        max_epochs=args.n_epochs,
        callbacks=[checkpoint_callback, lr_monitor],
        logger=wandb_logger,
        log_every_n_steps=50,
        gradient_clip_val=1.0,
        use_distributed_sampler=False,  # We handle distribution with our custom sampler
    )
    
    # Train
    print(f'\nStarting training on {args.devices} GPUs...')
    trainer.fit(model, datamodule=datamodule)
    
    print('\nTraining completed!')


if __name__ == '__main__':
    main()
