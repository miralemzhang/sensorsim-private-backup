"""
SimCLR Lightning Module
Self-supervised contrastive learning for time-series accelerometer data
"""

from typing import Any, Dict, Optional
import torch
import torch.nn as nn
try:
    import pytorch_lightning as pl
except ImportError:
    import lightning.pytorch as pl

from .projection import ProjectionHead
from ..utils.loss import nt_xent_loss_with_stats


class SimCLRModule(pl.LightningModule):
    """
    SimCLR contrastive learning module using PyTorch Lightning.
    
    Args:
        encoder: Backbone encoder (e.g., PSGModalityEncoderCLS)
        encoder_dim: Output dimension of encoder
        proj_dim: Projection head output dimension
        proj_hidden_dim: Projection head hidden dimension
        temperature: Temperature parameter for NT-Xent loss
        lr: Learning rate
        weight_decay: Weight decay for optimizer
        warmup_epochs: Number of warmup epochs
        max_epochs: Total number of training epochs
        augmentor: Callable that takes (B,C,T) and returns two augmented views
        log_stats: Whether to log positive/negative similarity statistics
    """
    
    def __init__(
        self,
        encoder: nn.Module,
        encoder_dim: int,
        proj_dim: int = 128,
        proj_hidden_dim: Optional[int] = None,
        temperature: float = 0.5,
        lr: float = 1e-3,
        weight_decay: float = 1e-4,
        warmup_epochs: int = 10,
        max_epochs: int = 100,
        augmentor: Optional[Any] = None,
        log_stats: bool = True,
    ):
        super().__init__()
        self.save_hyperparameters(ignore=['encoder', 'augmentor'])
        
        self.encoder = encoder
        self.projection = ProjectionHead(
            in_dim=encoder_dim,
            proj_dim=proj_dim,
            hidden_dim=proj_hidden_dim,
        )
        
        self.temperature = temperature
        self.lr = lr
        self.weight_decay = weight_decay
        self.warmup_epochs = warmup_epochs
        self.max_epochs = max_epochs
        self.augmentor = augmentor
        self.log_stats = log_stats
    
    def forward(self, x: torch.Tensor) -> torch.Tensor:
        """
        Forward pass through encoder and projection head.
        
        Args:
            x: Input tensor of shape (B, C, T)
        
        Returns:
            Projected embeddings of shape (B, proj_dim)
        """
        z = self.encoder(x)  # (B, encoder_dim)
        p = self.projection(z)  # (B, proj_dim)
        return p
    
    def training_step(self, batch: torch.Tensor, batch_idx: int) -> torch.Tensor:
        """
        Training step with contrastive loss.
        
        Args:
            batch: Input tensor of shape (B, C, T)
            batch_idx: Batch index
        
        Returns:
            Loss value
        """
        x = batch  # (B, C, T)
        
        # Generate two augmented views
        if self.augmentor is not None:
            x1, x2 = self.augmentor(x)
        else:
            # No augmentation (identity)
            x1, x2 = x, x.clone()
        
        # Encode both views
        z1 = self.encoder(x1)  # (B, encoder_dim)
        z2 = self.encoder(x2)  # (B, encoder_dim)
        
        # Project to contrastive space
        p1 = self.projection(z1)  # (B, proj_dim)
        p2 = self.projection(z2)  # (B, proj_dim)
        
        # Compute NT-Xent loss
        if self.log_stats:
            loss, stats = nt_xent_loss_with_stats(p1, p2, self.temperature)
            self.log('train/loss', loss, prog_bar=True, sync_dist=True)
            self.log('train/pos_sim', stats['pos_sim'], sync_dist=True)
            self.log('train/neg_sim', stats['neg_sim'], sync_dist=True)
        else:
            from ..utils.loss import nt_xent_loss
            loss = nt_xent_loss(p1, p2, self.temperature)
            self.log('train/loss', loss, prog_bar=True, sync_dist=True)
        
        return loss
    
    def validation_step(self, batch: torch.Tensor, batch_idx: int) -> torch.Tensor:
        """
        Validation step with contrastive loss.
        
        Args:
            batch: Input tensor of shape (B, C, T)
            batch_idx: Batch index
        
        Returns:
            Loss value
        """
        x = batch
        
        # Generate two augmented views
        if self.augmentor is not None:
            x1, x2 = self.augmentor(x)
        else:
            x1, x2 = x, x.clone()
        
        # Encode and project
        z1 = self.encoder(x1)
        z2 = self.encoder(x2)
        p1 = self.projection(z1)
        p2 = self.projection(z2)
        
        # Compute loss
        if self.log_stats:
            loss, stats = nt_xent_loss_with_stats(p1, p2, self.temperature)
            self.log('val/loss', loss, prog_bar=True, sync_dist=True)
            self.log('val/pos_sim', stats['pos_sim'], sync_dist=True)
            self.log('val/neg_sim', stats['neg_sim'], sync_dist=True)
        else:
            from ..utils.loss import nt_xent_loss
            loss = nt_xent_loss(p1, p2, self.temperature)
            self.log('val/loss', loss, prog_bar=True, sync_dist=True)
        
        return loss
    
    def configure_optimizers(self):
        """Configure optimizer and learning rate scheduler."""
        optimizer = torch.optim.AdamW(
            self.parameters(),
            lr=self.lr,
            weight_decay=self.weight_decay,
            betas=(0.9, 0.999),
        )
        
        # Cosine annealing with linear warmup
        # Note: steps_per_epoch will be set by trainer
        # For now, use epoch-based scheduling
        
        warmup_scheduler = torch.optim.lr_scheduler.LinearLR(
            optimizer,
            start_factor=0.01,
            end_factor=1.0,
            total_iters=self.warmup_epochs,
        )
        
        cosine_scheduler = torch.optim.lr_scheduler.CosineAnnealingLR(
            optimizer,
            T_max=self.max_epochs - self.warmup_epochs,
            eta_min=self.lr * 0.01,
        )
        
        scheduler = torch.optim.lr_scheduler.SequentialLR(
            optimizer,
            schedulers=[warmup_scheduler, cosine_scheduler],
            milestones=[self.warmup_epochs],
        )
        
        return {
            "optimizer": optimizer,
            "lr_scheduler": {
                "scheduler": scheduler,
                "interval": "epoch",
                "frequency": 1,
            },
        }
