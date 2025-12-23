"""
PyTorch Lightning DataModule for SimCLR Pretraining
"""

from pathlib import Path
from typing import Optional, Literal
import torch
from torch.utils.data import DataLoader, random_split
try:
    import pytorch_lightning as pl
except ImportError:
    import lightning.pytorch as pl

from .dataset import AccelDataset


class SimCLRDataModule(pl.LightningDataModule):
    """
    DataModule for SimCLR pretraining on accelerometer data.
    
    Args:
        data_root: Path to directory containing data files
        batch_size: Batch size for training
        val_split: Fraction of data to use for validation (0.0 to 1.0)
        num_workers: Number of worker processes for data loading
        pin_memory: Whether to pin memory for faster GPU transfer
        file_extension: File extension ('.npy' or '.pt')
        normalize: Normalization strategy ('dataset', 'sample', or None)
        input_format: Input shape format ('CT' or 'TC')
        seed: Random seed for train/val split
        max_samples: Maximum number of samples to load (None = all)
    """
    
    def __init__(
        self,
        data_root: str | Path,
        batch_size: int = 64,
        val_split: float = 0.1,
        num_workers: int = 4,
        pin_memory: bool = True,
        file_extension: str = '.npy',
        normalize: Optional[Literal['dataset', 'sample']] = 'sample',
        input_format: Literal['CT', 'TC'] = 'CT',
        seed: int = 42,
        max_samples: Optional[int] = None,
    ):
        super().__init__()
        self.data_root = Path(data_root)
        self.batch_size = batch_size
        self.val_split = val_split
        self.num_workers = num_workers
        self.pin_memory = pin_memory
        self.file_extension = file_extension
        self.normalize = normalize
        self.input_format = input_format
        self.seed = seed
        self.max_samples = max_samples
        
        self.train_dataset = None
        self.val_dataset = None
    
    def setup(self, stage: Optional[str] = None):
        """Setup datasets for training and validation."""
        if self.train_dataset is not None:
            return  # Already setup
        
        # Load full dataset
        full_dataset = AccelDataset(
            data_root=self.data_root,
            file_extension=self.file_extension,
            normalize=self.normalize,
            input_format=self.input_format,
            max_samples=self.max_samples,
        )
        
        # Split into train/val
        total_size = len(full_dataset)
        val_size = int(total_size * self.val_split)
        train_size = total_size - val_size
        
        generator = torch.Generator().manual_seed(self.seed)
        self.train_dataset, self.val_dataset = random_split(
            full_dataset,
            [train_size, val_size],
            generator=generator
        )
        
        print(f"Dataset split: {train_size} train, {val_size} val")
    
    def train_dataloader(self) -> DataLoader:
        """Return training dataloader."""
        return DataLoader(
            self.train_dataset,
            batch_size=self.batch_size,
            shuffle=True,
            num_workers=self.num_workers,
            pin_memory=self.pin_memory,
            drop_last=True,  # Drop last incomplete batch for SimCLR
            collate_fn=self._collate_fn,
        )
    
    def val_dataloader(self) -> DataLoader:
        """Return validation dataloader."""
        if len(self.val_dataset) == 0:
            return None
        
        return DataLoader(
            self.val_dataset,
            batch_size=self.batch_size,
            shuffle=False,
            num_workers=self.num_workers,
            pin_memory=self.pin_memory,
            collate_fn=self._collate_fn,
        )
    
    @staticmethod
    def _collate_fn(batch):
        """
        Collate function to stack tensors and ensure float32.
        
        Args:
            batch: List of tensors, each of shape (C, T)
        
        Returns:
            Stacked tensor of shape (B, C, T)
        """
        return torch.stack(batch).float()
