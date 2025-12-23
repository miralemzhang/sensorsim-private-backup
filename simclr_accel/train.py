"""
Training script for SimCLR accelerometer pretraining
"""

import argparse
from pathlib import Path
import torch
try:
    import pytorch_lightning as pl
    from pytorch_lightning.callbacks import ModelCheckpoint, LearningRateMonitor
    from pytorch_lightning.loggers import WandbLogger
except ImportError:
    import lightning.pytorch as pl
    from lightning.pytorch.callbacks import ModelCheckpoint, LearningRateMonitor
    from lightning.pytorch.loggers import WandbLogger
import sys

# Add parent directory to path to import from SimCLR
sys.path.insert(0, str(Path(__file__).parent.parent))

from simclr_accel.data import SimCLRDataModule
from simclr_accel.models import SimCLRModule

# Import encoder and augmentor from DiNO directory
sys.path.insert(0, str(Path(__file__).parent.parent / 'DiNO'))
from base_pretrain_model_cls import PSGModalityEncoderCLS
from augmentations import build_simclr_augmentor


def parse_args():
    parser = argparse.ArgumentParser(description="SimCLR Accelerometer Pretraining")
    
    # Data arguments
    parser.add_argument('--data_root', type=str, required=True,
                        help='Path to directory containing data files')
    parser.add_argument('--file_extension', type=str, default='.parquet',
                        choices=['.npy', '.pt', '.parquet'],
                        help='File extension for data files')
    parser.add_argument('--normalize', type=str, default='sample',
                        choices=['dataset', 'sample', 'none'],
                        help='Normalization strategy')
    parser.add_argument('--input_format', type=str, default='TC',
                        choices=['CT', 'TC'],
                        help='Input shape format (CT=(C,T), TC=(T,C))')
    
    # DataLoader arguments
    parser.add_argument('--batch_size', type=int, default=128,
                        help='Batch size for training')
    parser.add_argument('--val_split', type=float, default=0.1,
                        help='Fraction of data for validation')
    parser.add_argument('--num_workers', type=int, default=4,
                        help='Number of data loading workers')
    parser.add_argument('--max_samples', type=int, default=None,
                        help='Maximum number of samples to load (for debugging)')
    
    # Model arguments
    parser.add_argument('--encoder_dim', type=int, default=256,
                        help='Encoder output dimension')
    parser.add_argument('--proj_dim', type=int, default=128,
                        help='Projection head output dimension')
    parser.add_argument('--proj_hidden_dim', type=int, default=None,
                        help='Projection head hidden dimension (default: same as encoder_dim)')
    parser.add_argument('--conv_layers', type=str, 
                        default='[(256, 10, 5), (256, 3, 2), (128, 3, 2)]',
                        help='Convolutional feature layers as string')
    
    # Loss arguments
    parser.add_argument('--temperature', type=float, default=0.5,
                        help='Temperature parameter for NT-Xent loss')
    
    # Augmentation arguments
    parser.add_argument('--aug_policy', type=str, default='default',
                        help='Augmentation policy name')
    parser.add_argument('--aug_channel_mask_prob', type=float, default=0.3,
                        help='Channel masking probability')
    parser.add_argument('--aug_timestamp_mask_prob', type=float, default=0.5,
                        help='Timestamp masking probability')
    
    # Optimizer arguments
    parser.add_argument('--lr', type=float, default=1e-3,
                        help='Learning rate')
    parser.add_argument('--weight_decay', type=float, default=1e-4,
                        help='Weight decay')
    parser.add_argument('--warmup_epochs', type=int, default=10,
                        help='Number of warmup epochs')
    
    # Training arguments
    parser.add_argument('--max_epochs', type=int, default=100,
                        help='Maximum number of training epochs')
    parser.add_argument('--seed', type=int, default=42,
                        help='Random seed')
    parser.add_argument('--devices', type=int, default=1,
                        help='Number of GPUs')
    parser.add_argument('--strategy', type=str, default='auto',
                        help='Training strategy (auto, ddp, etc.)')
    parser.add_argument('--precision', type=str, default='32',
                        choices=['32', '16-mixed', 'bf16-mixed'],
                        help='Training precision')
    
    # Checkpoint arguments
    parser.add_argument('--checkpoint_dir', type=str, default='./checkpoints/simclr',
                        help='Directory to save checkpoints')
    parser.add_argument('--save_every_n_epochs', type=int, default=10,
                        help='Save checkpoint every N epochs')
    
    # Logging arguments
    parser.add_argument('--use_wandb', type=int, default=1,
                        help='Use Weights & Biases logging (1=yes, 0=no)')
    parser.add_argument('--wandb_project', type=str, default='simclr_accel_pretrain',
                        help='Weights & Biases project name')
    parser.add_argument('--wandb_name', type=str, default=None,
                        help='Weights & Biases run name')
    parser.add_argument('--log_stats', action='store_true',
                        help='Log positive/negative similarity statistics')
    
    return parser.parse_args()


def main():
    args = parse_args()
    
    # Set seed
    pl.seed_everything(args.seed)
    
    print("=" * 80)
    print("SimCLR Accelerometer Pretraining")
    print("=" * 80)
    print(f"Data root: {args.data_root}")
    print(f"Batch size: {args.batch_size}")
    print(f"Max epochs: {args.max_epochs}")
    print(f"Learning rate: {args.lr}")
    print(f"Temperature: {args.temperature}")
    print(f"Devices: {args.devices}")
    print("=" * 80)
    
    # Create DataModule
    datamodule = SimCLRDataModule(
        data_root=args.data_root,
        batch_size=args.batch_size,
        val_split=args.val_split,
        num_workers=args.num_workers,
        pin_memory=True,
        file_extension=args.file_extension,
        normalize=None if args.normalize == 'none' else args.normalize,
        input_format=args.input_format,
        seed=args.seed,
        max_samples=args.max_samples,
    )
    
    # Build encoder using PSGModalityEncoderCLS from DiNO
    # vit_small has 384 dimensions
    actual_encoder_dim = 384  # vit_small output dimension
    
    encoder = PSGModalityEncoderCLS(
        encoder_name='vit_small',  # Use ViT small for SimCLR
        proj_out=actual_encoder_dim,  # Match vit_small's 384 dim
        proj_hidden=512,
        freq=20,  # 20 Hz sampling rate
        win_sec=60,  # 60 second windows
        channel=3,  # X, Y, Z accelerometer channels
        lead_wise=0,
        patch_size=40,
        patch_size_ch=3,
        is_proj_head=0,  # We'll use SimCLR's own projection head
    )
    
    # Build augmentor - use dict for config
    aug_cfg = {
        'ssl_channel_mask_prob': args.aug_channel_mask_prob,
        'ssl_timestamp_mask_prob': args.aug_timestamp_mask_prob,
    }
    augmentor = build_simclr_augmentor(aug_cfg)
    
    # Create SimCLR module
    model = SimCLRModule(
        encoder=encoder,
        encoder_dim=actual_encoder_dim,  # Use actual encoder dimension
        proj_dim=args.proj_dim,
        proj_hidden_dim=args.proj_hidden_dim,
        temperature=args.temperature,
        lr=args.lr,
        weight_decay=args.weight_decay,
        warmup_epochs=args.warmup_epochs,
        max_epochs=args.max_epochs,
        augmentor=augmentor,
        log_stats=args.log_stats,
    )
    
    print(f"Encoder parameters: {sum(p.numel() for p in encoder.parameters()):,}")
    print(f"Total parameters: {sum(p.numel() for p in model.parameters()):,}")
    
    # Callbacks
    checkpoint_callback = ModelCheckpoint(
        dirpath=args.checkpoint_dir,
        filename='simclr-{epoch:03d}-{val/loss:.4f}',
        monitor='val/loss',
        mode='min',
        save_top_k=3,
        every_n_epochs=1,  # Save after every epoch (data is massive)
        save_last=True,
    )
    
    lr_monitor = LearningRateMonitor(logging_interval='epoch')
    
    callbacks = [checkpoint_callback, lr_monitor]
    
    # Logger
    if args.use_wandb:
        wandb_logger = WandbLogger(
            project=args.wandb_project,
            name=args.wandb_name,
            log_model=False,
        )
    else:
        wandb_logger = None
    
    # Trainer
    trainer = pl.Trainer(
        max_epochs=args.max_epochs,
        accelerator='gpu' if torch.cuda.is_available() else 'cpu',
        devices=args.devices,
        strategy=args.strategy,
        precision=args.precision,
        callbacks=callbacks,
        logger=wandb_logger,
        log_every_n_steps=50,
        gradient_clip_val=1.0,
        deterministic=False,
        enable_progress_bar=True,
    )
    
    # Train
    print("\nStarting training...")
    trainer.fit(model, datamodule=datamodule)
    
    print("\nTraining completed!")
    print(f"Best model saved to: {checkpoint_callback.best_model_path}")


if __name__ == '__main__':
    main()
