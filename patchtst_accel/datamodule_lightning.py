"""
PyTorch Lightning DataModule for NHANES Accelerometer Data
Handles distributed sampling correctly by deferring dataloader creation until after DDP setup
"""

import pytorch_lightning as pl
from torch.utils.data import DataLoader
from dataloader import NHANESAccelDataset, DistributedPatientShuffleSampler


class NHANESDataModule(pl.LightningDataModule):
    def __init__(
        self,
        manifest_csv: str,
        data_root: str,
        batch_size: int = 512,
        num_workers: int = 4,
        patch_len: int = 40,
        stride: int = 40,
    ):
        super().__init__()
        self.manifest_csv = manifest_csv
        self.data_root = data_root
        self.batch_size = batch_size
        self.num_workers = num_workers
        self.patch_len = patch_len
        self.stride = stride
        
        self.train_dataset = None
        self.val_dataset = None
    
    def setup(self, stage=None):
        """
        Called on every process in DDP.
        This is where we create datasets - after DDP is initialized.
        """
        if stage == 'fit' or stage is None:
            # Create datasets
            self.train_dataset = NHANESAccelDataset(
                manifest_csv=self.manifest_csv,
                data_root=self.data_root,
                split='train',
                patch_len=self.patch_len,
                stride=self.stride,
            )
            
            self.val_dataset = NHANESAccelDataset(
                manifest_csv=self.manifest_csv,
                data_root=self.data_root,
                split='val',
                patch_len=self.patch_len,
                stride=self.stride,
            )
    
    def train_dataloader(self):
        """
        Called after DDP is initialized.
        Now torch.distributed is available and we can safely create DistributedPatientShuffleSampler.
        """
        train_sampler = DistributedPatientShuffleSampler(
            self.train_dataset,
            shuffle=True,
            seed=42,
            drop_last=True,
        )
        
        return DataLoader(
            self.train_dataset,
            batch_size=self.batch_size,
            sampler=train_sampler,
            num_workers=self.num_workers,
            pin_memory=False,
            drop_last=True,
        )
    
    def val_dataloader(self):
        """Validation dataloader - no distributed sampling needed"""
        return DataLoader(
            self.val_dataset,
            batch_size=self.batch_size,
            shuffle=False,
            num_workers=self.num_workers,
            pin_memory=False,
        )
