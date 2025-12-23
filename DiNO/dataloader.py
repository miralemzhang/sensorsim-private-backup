"""
Dataloader for DiNO training
Supports .npy, .pt, and .parquet files (single files or directories)
"""

import torch
from torch.utils.data import Dataset, DataLoader
from pytorch_lightning import LightningDataModule
import numpy as np
from pathlib import Path
from typing import Optional, Dict, List
import glob


class AccelDataset(Dataset):
    """
    Dataset for loading accelerometer data.
    Matches the interface used in MELP/PatchTST pipelines.
    
    Args:
        data_path: Path to data file (.npy, .pt, .parquet) or directory containing such files
        normalize: Whether to apply min-max normalization (default: True)
        file_extension: File extension to look for if data_path is a directory (default: '.parquet')
    """
    
    def __init__(self, data_path: str, normalize: bool = True, file_extension: str = '.parquet', 
                 window_size: int = 1200, sampling_rate: int = 20):
        self.normalize = normalize
        self.file_extension = file_extension
        self.window_size = window_size  # 60 seconds * 20 Hz = 1200 timesteps
        self.sampling_rate = sampling_rate
        
        # Handle comma-separated paths (for multiple directories)
        if ',' in data_path:
            paths = [Path(p.strip()) for p in data_path.split(',')]
            print(f"Loading from {len(paths)} directories: {paths}")
            all_data = []
            for path in paths:
                if path.is_dir():
                    data = self._load_directory(path, file_extension)
                    all_data.append(data)
                else:
                    raise ValueError(f"Path does not exist or is not a directory: {path}")
            self.data = np.concatenate(all_data, axis=0)
        else:
            # Single path
            self.data_path = Path(data_path)
            # Check if path is directory or file
            if self.data_path.is_dir():
                # Load all files from directory
                self.data = self._load_directory(self.data_path, file_extension)
            elif self.data_path.is_file():
                # Load single file
                self.data = self._load_file(self.data_path)
            else:
                raise ValueError(f"Path does not exist: {self.data_path}")
        
        # Convert to tensor if numpy
        if isinstance(self.data, np.ndarray):
            self.data = torch.from_numpy(self.data).float()
        
        # Ensure 3D shape: (N, C, T)
        if self.data.ndim == 2:
            self.data = self.data.unsqueeze(1)  # (N, 1, T)
        
        print(f"Loaded {len(self)} samples from {self.data_path}")
        print(f"Data shape: {self.data.shape}")
        print(f"Window size: {self.window_size} timesteps ({self.window_size/self.sampling_rate:.1f} seconds at {self.sampling_rate}Hz)")
    
    def _load_directory(self, dir_path: Path, file_extension: str) -> np.ndarray:
        """Load all files with given extension from directory and chunk into windows"""
        # Search recursively for files
        pattern = str(dir_path / f"**/*{file_extension}")
        files = sorted(glob.glob(pattern, recursive=True))
        
        if not files:
            raise ValueError(f"No {file_extension} files found in {dir_path}")
        
        print(f"Found {len(files)} {file_extension} files in {dir_path}")
        
        all_windows = []
        for file_path in files:  # Process all files
            data = self._load_file(Path(file_path))
            
            # Convert to (C, T) format
            if data.ndim == 2:
                # (T, C) -> (C, T)
                data = data.T
            elif data.ndim == 3:
                # (N, C, T) -> process each sample
                for i in range(len(data)):
                    data_i = data[i]  # (C, T)
                    windows = self._chunk_into_windows(data_i)
                    all_windows.extend(windows)
                continue
            else:
                print(f"Warning: Skipping file with unexpected shape: {file_path} - {data.shape}")
                continue
            
            # Chunk into windows
            windows = self._chunk_into_windows(data)
            all_windows.extend(windows)
        
        if not all_windows:
            raise ValueError(f"No valid data loaded from {dir_path}")
        
        # Stack all windows: (N, C, window_size)
        return np.stack(all_windows, axis=0)
    
    def _chunk_into_windows(self, data: np.ndarray) -> list:
        """
        Chunk a single time series into fixed-size windows.
        Args:
            data: (C, T) array
        Returns:
            list of (C, window_size) arrays
        """
        C, T = data.shape
        windows = []
        
        # Create non-overlapping windows
        for start in range(0, T - self.window_size + 1, self.window_size):
            end = start + self.window_size
            window = data[:, start:end]  # (C, window_size)
            windows.append(window)
        
        return windows
    
    def _load_file(self, file_path: Path) -> np.ndarray:
        """Load data from a single file"""
        if file_path.suffix == '.npy':
            return np.load(file_path, mmap_mode='r')
        elif file_path.suffix == '.pt':
            data = torch.load(file_path, map_location='cpu')
            if isinstance(data, dict):
                if 'data' in data:
                    data = data['data']
                elif 'x' in data:
                    data = data['x']
                else:
                    raise ValueError(f"Unknown .pt dict format. Keys: {list(data.keys())}")
            return data.numpy() if isinstance(data, torch.Tensor) else data
        elif file_path.suffix == '.parquet':
            import pandas as pd
            df = pd.read_parquet(file_path)
            numeric_cols = df.select_dtypes(include=[np.number]).columns
            return df[numeric_cols].values
        else:
            raise ValueError(f"Unsupported file format: {file_path.suffix}")
    
    def __len__(self) -> int:
        return len(self.data)
    
    def __getitem__(self, idx: int) -> Dict[str, torch.Tensor]:
        x = self.data[idx]  # (C, T)
        
        if self.normalize:
            x = self._normalize(x)
        
        # Return dict format to match MELP interface
        return {"psg": x}
    
    def _normalize(self, x: torch.Tensor) -> torch.Tensor:
        """
        Min-max normalization matching MELP/PatchTST:
        1. Clip to [-4, 4]
        2. Min-max scale to [-4, 4] range
        """
        x = torch.clamp(x, min=-4.0, max=4.0)
        x_min = x.min()
        x_max = x.max()
        span = x_max - x_min
        
        if span < 1e-6:
            return torch.zeros_like(x)
        
        x = (x - x_min) * (8.0 / span) - 4.0
        return x


class DiNODataModule(LightningDataModule):
    """
    Lightning DataModule for DiNO training.
    
    Args:
        train_data_path: Path to training data file
        val_data_path: Optional path to validation data (if None, uses 10% split)
        batch_size: Batch size for training
        num_workers: Number of data loading workers
        val_split: Validation split ratio if no val_data_path
        normalize: Whether to apply normalization
    """
    
    def __init__(
        self,
        train_data_path: str,
        val_data_path: Optional[str] = None,
        batch_size: int = 256,
        num_workers: int = 4,
        val_split: float = 0.1,
        normalize: bool = True,
        file_extension: str = '.parquet',
        window_size: int = 1200,  # 60 seconds at 20Hz
        sampling_rate: int = 20,
    ):
        super().__init__()
        self.train_data_path = train_data_path
        self.val_data_path = val_data_path
        self.batch_size = batch_size
        self.num_workers = num_workers
        self.val_split = val_split
        self.normalize = normalize
        self.file_extension = file_extension
        self.window_size = window_size
        self.sampling_rate = sampling_rate
    
    def setup(self, stage: Optional[str] = None):
        """Setup train/val datasets"""
        if stage == "fit" or stage is None:
            full_dataset = AccelDataset(
                data_path=self.train_data_path,
                normalize=self.normalize,
                file_extension=self.file_extension,
                window_size=self.window_size,
                sampling_rate=self.sampling_rate,
            )
            
            if self.val_data_path is not None:
                self.train_dataset = full_dataset
                self.val_dataset = AccelDataset(
                    data_path=self.val_data_path,
                    normalize=self.normalize,
                    file_extension=self.file_extension,
                    window_size=self.window_size,
                    sampling_rate=self.sampling_rate,
                )
            else:
                from torch.utils.data import random_split
                val_size = int(len(full_dataset) * self.val_split)
                train_size = len(full_dataset) - val_size
                self.train_dataset, self.val_dataset = random_split(
                    full_dataset, [train_size, val_size]
                )
    
    def train_dataloader(self) -> DataLoader:
        return DataLoader(
            self.train_dataset,
            batch_size=self.batch_size,
            shuffle=True,
            num_workers=self.num_workers,
            pin_memory=True,
            drop_last=True,
        )
    
    def val_dataloader(self) -> DataLoader:
        return DataLoader(
            self.val_dataset,
            batch_size=self.batch_size,
            shuffle=False,
            num_workers=self.num_workers,
            pin_memory=True,
            drop_last=False,
        )
