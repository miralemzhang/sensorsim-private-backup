"""
Each 10-min file is split into 10 separate 1-min windows
"""

import numpy as np
import pandas as pd
import torch
from torch.utils.data import Dataset, DataLoader
from pathlib import Path
from typing import List
from sklearn.preprocessing import StandardScaler


class NHANESAccelDataset(Dataset):
    """
    Simple NHANES dataset - one 1-min window per sample (like MELP)
    No multi-file sequences, no complex initialization
    """
    
    def __init__(
        self,
        manifest_csv: str,
        data_root: str,
        split: str = 'train',
        fs: float = 20.0,
        window_size: int = 1200,  # 1 minute at 20Hz
        patch_len: int = 40,
        stride: int = 40,
        standardize: bool = True,
    ):
        """
        Args:
            manifest_csv: Path to CSV with patient_id and split columns
            data_root: Comma-separated paths to NHANES directories
            split: 'train', 'val', or 'test'
            fs: Sampling frequency (Hz)
            window_size: Window size in samples (1200 = 1 min at 20Hz)
            patch_len: Patch length for PatchTST
            stride: Stride for patching
            standardize: Whether to standardize data
        """
        self.fs = fs
        self.window_size = window_size
        self.patch_len = patch_len
        self.stride = stride
        self.standardize = standardize
        
        # Handle comma-separated data roots
        self.data_roots = [Path(p.strip()) for p in str(data_root).split(',')]
        
        # File cache
        self.file_cache = {}
        self.cache_hits = 0
        self.cache_misses = 0
        
        # Load manifest and filter by split
        manifest = pd.read_csv(manifest_csv)
        manifest = manifest[manifest['split'] == split]
        
        if manifest.empty:
            raise ValueError(f"No patients found for split '{split}'")
        
        # Build list of (patient_id, file_path, window_idx) tuples
        # Each 10-min file will be split into 10 separate 1-min windows
        self.samples: List[tuple] = []
        unique_pids = {}
        
        for _, row in manifest.iterrows():
            pid = str(row['patient_id'])
            
            # Search for patient in all data roots
            found_files = []
            for data_root in self.data_roots:
                pid_dir = data_root / pid
                if pid_dir.exists():
                    files = sorted(pid_dir.glob(f"NHANES_{pid}_*.parquet"))
                    if files:
                        found_files = files
                        break
            
            if not found_files:
                continue
            
            if pid not in unique_pids:
                unique_pids[pid] = len(unique_pids)
            
            # Split each 10-min file into 10 separate 1-min windows
            for f in found_files:
                n_windows = 10  # 10 minutes / 1 minute per window
                for window_idx in range(n_windows):
                    self.samples.append((pid, f, window_idx))
        
        if not self.samples:
            raise RuntimeError(f"No data found for split '{split}'")
        
        self._pid_map = unique_pids
        print(f"✅ Loaded {len(self.samples):,} 1-min windows from {len(unique_pids)} "
              f"participants for split '{split}' (searched {len(self.data_roots)} data roots).")
    
    def __len__(self):
        return len(self.samples)
    
    def _load_file_cached(self, file_path: Path) -> np.ndarray:
        """Load a single file with caching"""
        file_str = str(file_path)
        if file_str in self.file_cache:
            self.cache_hits += 1
            return self.file_cache[file_str]
        
        self.cache_misses += 1
        df = pd.read_parquet(file_path)
        x = df[['X', 'Y', 'Z']].values.astype(np.float32)
        
        # Cache the file (limit to 100k files ~5GB)
        if len(self.file_cache) < 100000:
            self.file_cache[file_str] = x
        
        return x
    
    def _create_patches(self, x: np.ndarray) -> np.ndarray:
        """
        Create patches from time series [1200, 3] -> [30, 3, 40]
        """
        seq_len = x.shape[0]
        num_patch = (seq_len - self.patch_len) // self.stride + 1
        
        patches = []
        for i in range(num_patch):
            start = i * self.stride
            end = start + self.patch_len
            patch = x[start:end, :]  # [patch_len, 3]
            patches.append(patch.T)  # Transpose to [3, patch_len]
        
        return np.array(patches)  # [num_patch, 3, patch_len]
    
    def get_cache_stats(self):
        """Return cache statistics"""
        total_accesses = self.cache_hits + self.cache_misses
        hit_rate = self.cache_hits / total_accesses if total_accesses > 0 else 0
        return {
            'cache_size': len(self.file_cache),
            'cache_hits': self.cache_hits,
            'cache_misses': self.cache_misses,
            'hit_rate': hit_rate
        }
    
    def __getitem__(self, idx: int):
        """
        Returns:
            torch.Tensor: [num_patch, 3, patch_len] patched accelerometer data
        """
        pid, file_path, window_idx = self.samples[idx]
        
        # Load file with caching
        x = self._load_file_cached(file_path)
        
        # Extract the 1-minute window from 10-min file
        start_idx = window_idx * self.window_size
        end_idx = start_idx + self.window_size
        x = x[start_idx:end_idx, :]  # [1200, 3]
        
        # Pad if needed (shouldn't happen with properly formatted files)
        if len(x) < self.window_size:
            pad_len = self.window_size - len(x)
            x = np.pad(x, ((0, pad_len), (0, 0)), mode='edge')
        
        # Standardize per-sample (simple approach like MELP)
        if self.standardize:
            x = (x - x.mean(axis=0, keepdims=True)) / (x.std(axis=0, keepdims=True) + 1e-8)
        
        # Create patches
        x_patches = self._create_patches(x)  # [num_patch, 3, patch_len]
        
        return torch.FloatTensor(x_patches)


def get_dataloaders(
    manifest_csv: str,
    data_root: str,
    patch_len: int = 40,
    stride: int = 40,
    batch_size: int = 64,
    num_workers: int = 0,
):
    """
    Simple helper to create train/val/test dataloaders
    """
    train_dataset = NHANESAccelDataset(
        manifest_csv=manifest_csv,
        data_root=data_root,
        split='train',
        patch_len=patch_len,
        stride=stride,
    )
    
    val_dataset = NHANESAccelDataset(
        manifest_csv=manifest_csv,
        data_root=data_root,
        split='val',
        patch_len=patch_len,
        stride=stride,
    )
    
    train_loader = DataLoader(
        train_dataset,
        batch_size=batch_size,
        shuffle=True,
        num_workers=num_workers,
        pin_memory=True,
        drop_last=True,
    )
    
    val_loader = DataLoader(
        val_dataset,
        batch_size=batch_size,
        shuffle=False,
        num_workers=num_workers,
        pin_memory=True,
    )
    
    return train_loader, val_loader, train_dataset, val_dataset
