"""
Accelerometer Dataset for SimCLR Pretraining
Loads preprocessed time-series data from .npy or .pt files.
"""

from pathlib import Path
from typing import Optional, Tuple, Literal
import numpy as np
import torch
from torch.utils.data import Dataset
import pickle


class AccelDataset(Dataset):
    """
    Dataset for accelerometer time-series data.
    
    Expected file structure:
        data_root/
            sample_0001.npy  # shape: (C, T) or (T, C)
            sample_0002.npy
            ...
    
    Each file contains a single time-series sample as float array.
    
    Args:
        data_root: Path to directory containing .npy or .pt files
        file_extension: File extension to look for ('.npy' or '.pt')
        normalize: Normalization strategy:
            - 'dataset': Use dataset-level mean/std (computed once and cached)
            - 'sample': Per-sample z-score normalization
            - None: No normalization
        input_format: Expected shape format ('CT' for (C,T) or 'TC' for (T,C))
        stats_cache_path: Path to cache dataset statistics (for 'dataset' normalize)
        max_samples: Maximum number of samples to load (None = all)
    """
    
    def __init__(
        self,
        data_root: str | Path,
        file_extension: str = '.npy',
        normalize: Optional[Literal['dataset', 'sample']] = 'sample',
        input_format: Literal['CT', 'TC'] = 'CT',
        stats_cache_path: Optional[str | Path] = None,
        max_samples: Optional[int] = None,
        parquet_columns: list[str] = None,
        window_size: int = 1200,  # 60 seconds at 20Hz
        sampling_rate: int = 20,
    ):
        self.file_extension = file_extension
        self.normalize = normalize
        self.input_format = input_format
        self.parquet_columns = parquet_columns or ['X', 'Y', 'Z']
        self.window_size = window_size
        self.sampling_rate = sampling_rate
        
        # Handle comma-separated paths (for multiple directories)
        if isinstance(data_root, str) and ',' in data_root:
            roots = [Path(p.strip()) for p in data_root.split(',')]
            print(f"Loading from {len(roots)} directories: {roots}")
            all_files = []
            for root in roots:
                if not root.exists():
                    raise ValueError(f"Data root does not exist: {root}")
                # Find files in this directory
                if file_extension == '.parquet':
                    pattern = f"**/*{file_extension}"
                    files = sorted(root.glob(pattern))
                else:
                    files = sorted(root.glob(f"*{file_extension}"))
                all_files.extend(files)
                print(f"  Found {len(files)} files in {root}")
            
            # Limit files if specified
            if max_samples is not None:
                all_files = all_files[:max_samples]
            self.file_paths = all_files
            self.data_root = roots[0]  # For compatibility
        else:
            # Single directory
            self.data_root = Path(data_root)
            if not self.data_root.exists():
                raise ValueError(f"Data root does not exist: {self.data_root}")
            
            # Find all data files (search recursively for parquet files)
            if file_extension == '.parquet':
                pattern = f"**/*{file_extension}"
                all_files = sorted(self.data_root.glob(pattern))
                # Limit files for testing/faster loading
                if max_samples is not None:
                    all_files = all_files[:max_samples]
                self.file_paths = all_files
            else:
                self.file_paths = sorted(self.data_root.glob(f"*{file_extension}"))
                if max_samples is not None:
                    self.file_paths = self.file_paths[:max_samples]
        
        if len(self.file_paths) == 0:
            raise ValueError(f"No {file_extension} files found")
        
        print(f"Found {len(self.file_paths)} {file_extension} files in {self.data_root}")
        print(f"Window size: {self.window_size} timesteps ({self.window_size/self.sampling_rate:.1f} seconds at {self.sampling_rate}Hz)")
        
        # Build index of all windows across all files
        self._build_window_index()
        
        # Compute or load dataset statistics if needed
        self.mean = None
        self.std = None
        
        if normalize == 'dataset':
            if stats_cache_path is None:
                stats_cache_path = self.data_root / f"dataset_stats{file_extension.replace('.', '_')}.pkl"
            else:
                stats_cache_path = Path(stats_cache_path)
            
            if stats_cache_path.exists():
                print(f"Loading cached dataset statistics from {stats_cache_path}")
                with open(stats_cache_path, 'rb') as f:
                    stats = pickle.load(f)
                self.mean = torch.tensor(stats['mean'], dtype=torch.float32)
                self.std = torch.tensor(stats['std'], dtype=torch.float32)
            else:
                print(f"Computing dataset statistics (this may take a while)...")
                self._compute_dataset_stats()
                stats_cache_path.parent.mkdir(parents=True, exist_ok=True)
                with open(stats_cache_path, 'wb') as f:
                    pickle.dump({
                        'mean': self.mean.numpy(),
                        'std': self.std.numpy()
                    }, f)
                print(f"Cached statistics to {stats_cache_path}")
    
    def _compute_dataset_stats(self) -> None:
        """Compute dataset-level mean and std per channel."""
        print("Computing dataset statistics...")
        
        # Accumulate statistics using Welford's online algorithm
        count = 0
        mean = None
        M2 = None
        
        for i, path in enumerate(self.file_paths):
            if i % 1000 == 0:
                print(f"  Processing {i}/{len(self.file_paths)}...")
            
            x = self._load_file(path)
            x = self._ensure_channel_first(x)  # (C, T)
            
            if mean is None:
                C = x.shape[0]
                mean = torch.zeros(C, dtype=torch.float64)
                M2 = torch.zeros(C, dtype=torch.float64)
            
            # Welford's online algorithm for each channel
            for c in range(x.shape[0]):
                vals = x[c].double()
                for val in vals:
                    count += 1
                    delta = val - mean[c]
                    mean[c] += delta / count
                    delta2 = val - mean[c]
                    M2[c] += delta * delta2
        
        variance = M2 / count
        std = torch.sqrt(variance)
        
        self.mean = mean.float().view(-1, 1)  # (C, 1) for broadcasting
        self.std = std.float().view(-1, 1)
        
        print(f"Dataset statistics computed:")
        print(f"  Mean: {self.mean.squeeze().tolist()}")
        print(f"  Std: {self.std.squeeze().tolist()}")
    
    def _build_window_index(self) -> None:
        """Build an index of (file_idx, window_start) for all valid windows."""
        self.window_index = []
        
        for file_idx, path in enumerate(self.file_paths):
            # Load file to check length
            x = self._load_file(path)
            x = self._ensure_channel_first(x)  # (C, T)
            T = x.shape[1]
            
            # Create non-overlapping windows
            for start in range(0, T - self.window_size + 1, self.window_size):
                self.window_index.append((file_idx, start))
        
        print(f"Created {len(self.window_index)} windows from {len(self.file_paths)} files")
    
    def _load_file(self, path: Path) -> torch.Tensor:
        """Load a single file and convert to torch tensor."""
        if path.suffix == '.npy':
            data = np.load(path)
            return torch.from_numpy(data).float()
        elif path.suffix == '.pt':
            return torch.load(path).float()
        elif path.suffix == '.parquet':
            import pandas as pd
            df = pd.read_parquet(path)
            data = df[self.parquet_columns].values
            return torch.from_numpy(data).float()
        else:
            raise ValueError(f"Unsupported file extension: {path.suffix}")
    
    def _ensure_channel_first(self, x: torch.Tensor) -> torch.Tensor:
        """Convert to (C, T) format if needed."""
        if self.input_format == 'TC':
            return x.transpose(0, 1)  # (T, C) -> (C, T)
        return x  # Already (C, T)
    
    def __len__(self) -> int:
        return len(self.window_index)
    
    def __getitem__(self, idx: int) -> torch.Tensor:
        """
        Returns:
            x: torch.Tensor of shape (C, window_size)
        """
        file_idx, window_start = self.window_index[idx]
        path = self.file_paths[file_idx]
        
        # Load file
        x = self._load_file(path)
        x = self._ensure_channel_first(x)  # (C, T)
        
        # Extract window
        window_end = window_start + self.window_size
        x = x[:, window_start:window_end]  # (C, window_size)
        
        # Normalization
        if self.normalize == 'dataset':
            x = (x - self.mean) / (self.std + 1e-8)
        elif self.normalize == 'sample':
            # Per-sample z-score: normalize each channel independently
            mean = x.mean(dim=1, keepdim=True)  # (C, 1)
            std = x.std(dim=1, keepdim=True)    # (C, 1)
            x = (x - mean) / (std + 1e-8)
        
        return x
