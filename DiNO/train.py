"""
Training script for DiNO
"""

import os
import argparse
from pathlib import Path
import torch
from pytorch_lightning import Trainer
from pytorch_lightning.callbacks import ModelCheckpoint, LearningRateMonitor
from pytorch_lightning.loggers import WandbLogger

from dino_model_cls import DINOCLSModel
from dataloader import DiNODataModule


def main(args):
    # Set up data module
    datamodule = DiNODataModule(
        train_data_path=args.train_data_path,
        val_data_path=args.val_data_path,
        batch_size=args.batch_size,
        num_workers=args.num_workers,
        val_split=args.val_split,
        normalize=True,
        file_extension='.parquet',  # NHANES data uses parquet format
    )
    
    # Set up model
    model = DINOCLSModel(
        psg_encoder_name=args.encoder_name,
        shared_emb_dim=args.emb_dim,
        out_dim=args.out_dim,
        patch_out_dim=args.patch_out_dim,
        student_temp=args.student_temp,
        teacher_temp_warmup=args.teacher_temp_warmup,
        teacher_temp_final=args.teacher_temp_final,
        teacher_temp_warmup_iters=args.teacher_temp_warmup_iters,
        base_momentum=args.base_momentum,
        use_koleo=args.use_koleo,
        koleo_lambda=args.koleo_lambda,
        ibot_lambda=args.ibot_lambda,
        lr=args.lr,
        weight_decay=args.weight_decay,
        simclr_augmentation=args.augmentation_config,
        n_local_crops=args.n_local_crops,
        patch_size_time=args.patch_size_time,
        lead_wise=args.lead_wise,
        patch_size_ch=args.patch_size_ch,
    )
    
    # Set up callbacks
    checkpoint_callback = ModelCheckpoint(
        dirpath=args.checkpoint_dir,
        filename='dino-{epoch:02d}-{train/loss:.4f}',
        save_top_k=3,
        monitor='train/loss',
        mode='min',
        save_last=True,
        every_n_epochs=1,
    )
    
    lr_monitor = LearningRateMonitor(logging_interval='step')
    
    # Set up logger
    logger = None
    if args.use_wandb:
        logger = WandbLogger(
            project=args.wandb_project,
            name=args.wandb_run_name,
            save_dir=args.log_dir,
        )
    
    # Set up trainer
    trainer = Trainer(
        max_epochs=args.max_epochs,
        accelerator='gpu',
        devices=args.devices,
        strategy='ddp' if args.devices > 1 else 'auto',
        precision=args.precision,
        callbacks=[checkpoint_callback, lr_monitor],
        logger=logger,
        log_every_n_steps=args.log_every_n_steps,
        val_check_interval=args.val_check_interval,
        gradient_clip_val=args.gradient_clip_val,
        accumulate_grad_batches=args.accumulate_grad_batches,
    )
    
    # Train
    trainer.fit(model, datamodule=datamodule)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description='Train DiNO on accelerometer data')
    
    # Data arguments
    parser.add_argument('--train_data_path', type=str, required=True,
                        help='Path to training data (.npy, .pt, or .parquet)')
    parser.add_argument('--val_data_path', type=str, default=None,
                        help='Path to validation data (optional)')
    parser.add_argument('--batch_size', type=int, default=256,
                        help='Batch size per GPU')
    parser.add_argument('--num_workers', type=int, default=4,
                        help='Number of data loading workers')
    parser.add_argument('--val_split', type=float, default=0.1,
                        help='Validation split ratio if no val_data_path')
    
    # Model arguments
    parser.add_argument('--encoder_name', type=str, default='vit_base',
                        choices=['vit_tiny', 'vit_small', 'vit_middle', 'vit_base', 'vit_large', 'vit_xl'],
                        help='ViT encoder architecture')
    parser.add_argument('--emb_dim', type=int, default=768,
                        help='Embedding dimension')
    parser.add_argument('--out_dim', type=int, default=2048,
                        help='Global projection output dimension')
    parser.add_argument('--patch_out_dim', type=int, default=2048,
                        help='Patch projection output dimension')
    parser.add_argument('--patch_size_time', type=int, default=40,
                        help='Patch size in time dimension')
    parser.add_argument('--lead_wise', type=int, default=0,
                        help='Lead-wise patching (0=channel-wise, 1=lead-wise)')
    parser.add_argument('--patch_size_ch', type=int, default=4,
                        help='Patch size in channel dimension (if lead_wise=1)')
    
    # DiNO hyperparameters
    parser.add_argument('--student_temp', type=float, default=0.1,
                        help='Student temperature')
    parser.add_argument('--teacher_temp_warmup', type=float, default=0.04,
                        help='Teacher temperature warmup start')
    parser.add_argument('--teacher_temp_final', type=float, default=0.07,
                        help='Teacher temperature final value')
    parser.add_argument('--teacher_temp_warmup_iters', type=int, default=10000,
                        help='Teacher temperature warmup iterations')
    parser.add_argument('--base_momentum', type=float, default=0.996,
                        help='Base EMA momentum for teacher')
    parser.add_argument('--use_koleo', type=int, default=1,
                        help='Use KoLeo regularization (0=False, 1=True)')
    parser.add_argument('--koleo_lambda', type=float, default=0.1,
                        help='Weight for KoLeo loss')
    parser.add_argument('--ibot_lambda', type=float, default=1.0,
                        help='Weight for iBOT patch loss')
    parser.add_argument('--n_local_crops', type=int, default=2,
                        help='Number of local crops')
    
    # Augmentation (passed as dict - can extend this)
    parser.add_argument('--augmentation_config', type=dict, default=None,
                        help='Augmentation configuration dictionary')
    
    # Training arguments
    parser.add_argument('--lr', type=float, default=2e-4,
                        help='Learning rate')
    parser.add_argument('--weight_decay', type=float, default=0.2,
                        help='Weight decay')
    parser.add_argument('--max_epochs', type=int, default=100,
                        help='Maximum number of epochs')
    parser.add_argument('--devices', type=int, default=8,
                        help='Number of GPUs to use')
    parser.add_argument('--precision', type=str, default='16-mixed',
                        help='Training precision')
    parser.add_argument('--gradient_clip_val', type=float, default=1.0,
                        help='Gradient clipping value')
    parser.add_argument('--accumulate_grad_batches', type=int, default=1,
                        help='Accumulate gradients over N batches')
    
    # Logging and checkpointing
    parser.add_argument('--checkpoint_dir', type=str, default='./checkpoints/dino',
                        help='Directory to save checkpoints')
    parser.add_argument('--log_dir', type=str, default='./logs',
                        help='Directory for logs')
    parser.add_argument('--log_every_n_steps', type=int, default=50,
                        help='Log every N steps')
    parser.add_argument('--val_check_interval', type=float, default=1.0,
                        help='Validation check interval')
    parser.add_argument('--use_wandb', type=int, default=1,
                        help='Use Weights & Biases logging (0=False, 1=True)')
    parser.add_argument('--wandb_project', type=str, default='dino-accel',
                        help='W&B project name')
    parser.add_argument('--wandb_run_name', type=str, default=None,
                        help='W&B run name')
    
    args = parser.parse_args()
    
    # Convert int flags to bool
    args.use_koleo = bool(args.use_koleo)
    args.use_wandb = bool(args.use_wandb)
    
    # Create directories
    os.makedirs(args.checkpoint_dir, exist_ok=True)
    os.makedirs(args.log_dir, exist_ok=True)
    
    main(args)
