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
from tqdm import tqdm
from torch.utils.data import Sampler
import random
import math


class PatientShuffleSampler(Sampler):
    """
    Sampler that shuffles at patient level, NOT at sample level.
    Memory efficient - only shuffles patient order, yields samples sequentially within each patient.
    """
    def __init__(self, dataset):
        self.dataset = dataset
        self.num_patients = len(dataset.patient_ids)
        
    def __iter__(self):
        # Shuffle patient order (only ~12k patients, not 132M samples)
        patient_order = list(range(self.num_patients))
        random.shuffle(patient_order)
        
        # Yield samples from each patient sequentially (no shuffling within patient)
        for patient_idx in patient_order:
            start_idx, num_samples = self.dataset.patient_sample_ranges[patient_idx]
            for sample_idx in range(start_idx, start_idx + num_samples):
                yield sample_idx
    
    def __len__(self):
        return len(self.dataset)


class DistributedPatientShuffleSampler(Sampler):
    """
    Distributed sampler that shuffles at patient level across multiple GPUs.
    Each GPU gets a subset of patients, maintaining patient-level shuffling.
    DDP-compatible version of PatientShuffleSampler.
    
    Falls back to single-GPU mode if DDP is not initialized yet.
    """
    def __init__(self, dataset, num_replicas=None, rank=None, shuffle=True, seed=0, drop_last=False):
        # Check if we're in distributed mode
        if num_replicas is None:
            if torch.distributed.is_available() and torch.distributed.is_initialized():
                num_replicas = torch.distributed.get_world_size()
            else:
                # Not in DDP mode yet, will be set to 1 (single GPU)
                num_replicas = 1
        
        if rank is None:
            if torch.distributed.is_available() and torch.distributed.is_initialized():
                rank = torch.distributed.get_rank()
            else:
                # Not in DDP mode yet, will be set to 0
                rank = 0
        
        self.dataset = dataset
        self.num_replicas = num_replicas
        self.rank = rank
        self.epoch = 0
        self.drop_last = drop_last
        self.shuffle = shuffle
        self.seed = seed
        
        # Get patient information
        self.num_patients = len(dataset.patient_ids)
        self.patient_sample_ranges = dataset.patient_sample_ranges
        
        # Divide patients across GPUs
        # Each GPU gets a subset of patients
        patients_per_replica = int(math.ceil(self.num_patients / self.num_replicas))
        
        # Calculate total samples this rank will process
        start_patient = self.rank * patients_per_replica
        end_patient = min(start_patient + patients_per_replica, self.num_patients)
        
        # Count samples for this rank's patients
        total_samples = 0
        for patient_idx in range(start_patient, end_patient):
            _, num_samples = self.patient_sample_ranges[patient_idx]
            total_samples += num_samples
        
        self.num_samples = total_samples
        self.total_size = self.num_samples * self.num_replicas
        
    def __iter__(self):
        # Deterministic shuffling based on epoch and seed
        if self.shuffle:
            g = torch.Generator()
            g.manual_seed(self.seed + self.epoch)
            patient_order = torch.randperm(self.num_patients, generator=g).tolist()
        else:
            patient_order = list(range(self.num_patients))
        
        # Divide patients across ranks
        patients_per_replica = int(math.ceil(self.num_patients / self.num_replicas))
        start_patient = self.rank * patients_per_replica
        end_patient = min(start_patient + patients_per_replica, self.num_patients)
        
        # Get patient subset for this rank
        my_patients = patient_order[start_patient:end_patient]
        
        # Yield samples from each patient sequentially
        for patient_idx in my_patients:
            start_idx, num_samples = self.patient_sample_ranges[patient_idx]
            for sample_idx in range(start_idx, start_idx + num_samples):
                yield sample_idx
    
    def __len__(self):
        return self.num_samples
    
    def set_epoch(self, epoch):
        """
        Sets the epoch for this sampler. When shuffle=True, this ensures all replicas
        use a different random ordering for each epoch. Otherwise, the next iteration
        would always use the same ordering.
        """
        self.epoch = epoch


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
        print(f"📋 Loading manifest from {manifest_csv}...")
        manifest = pd.read_csv(manifest_csv)
        manifest = manifest[manifest['split'] == split]
        
        if manifest.empty:
            raise ValueError(f"No patients found for split '{split}'")
        
        # Load pre-built file index
        import json
        index_path = Path(__file__).parent.parent / "patient_file_index.json"
        print(f"📁 Loading file index from {index_path}...")
        with open(index_path) as f:
            self.file_index_raw = json.load(f)
        print(f"   ✅ Loaded index for {len(self.file_index_raw):,} patients")
        
        # Will convert string paths to Path objects lazily on first access
        self.file_index_converted = {}
        
        # Store just patient IDs
        self.patient_ids = manifest['patient_id'].astype(str).tolist()
        self.n_windows = 10  # 10 windows per 10-min file
        
        # Build patient index for quick lookup: patient_idx -> (start_sample_idx, num_samples)
        print(f"   Building sample index...")
        self.patient_sample_ranges = []
        self.patient_start_indices = []  # For binary search
        cumulative_samples = 0
        
        for pid in self.patient_ids:
            files = self.file_index_raw.get(pid, [])
            num_samples = len(files) * self.n_windows
            self.patient_sample_ranges.append((cumulative_samples, num_samples))
            self.patient_start_indices.append(cumulative_samples)
            cumulative_samples += num_samples
        
        self.total_samples = cumulative_samples
        
        print(f"✅ Manifest loaded: {len(self.patient_ids):,} patients for split '{split}'")
        print(f"   Total samples: {self.total_samples:,}")
        
        # Patient ID to index mapping for contrastive learning
        self._pid_map = {pid: idx for idx, pid in enumerate(self.patient_ids)}
    
    def __len__(self):
        return self.total_samples
    
    def _load_file_cached(self, file_path: Path) -> np.ndarray:
        """Load a single file with caching"""
        file_str = str(file_path)
        if file_str in self.file_cache:
            self.cache_hits += 1
            return self.file_cache[file_str]
        
        self.cache_misses += 1
        try:
            df = pd.read_parquet(file_path)
            x = df[['X', 'Y', 'Z']].values.astype(np.float32)
        except (OSError, Exception) as e:
            # Handle corrupted parquet files
            print(f"Warning: Failed to read {file_path}: {e}. Returning zeros.")
            x = np.zeros((self.window_size * 10, 3), dtype=np.float32)  # 10-min file
        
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
    
    def _find_patient_files(self, pid: str):
        """Find all files for a patient using pre-built index"""
        # Convert paths lazily on first access
        if pid not in self.file_index_converted:
            if pid in self.file_index_raw:
                self.file_index_converted[pid] = [Path(p) for p in self.file_index_raw[pid]]
            else:
                self.file_index_converted[pid] = []
        
        return self.file_index_converted[pid]
    
    def __getitem__(self, idx: int):
        """
        Returns:
            torch.Tensor: [num_patch, 3, patch_len] patched accelerometer data
        """
        # Binary search to find which patient this sample belongs to
        import bisect
        patient_idx = bisect.bisect_right(self.patient_start_indices, idx) - 1
        start_idx, num_samples = self.patient_sample_ranges[patient_idx]
        local_idx = idx - start_idx
        
        pid = self.patient_ids[patient_idx]
        files = self._find_patient_files(pid)
        
        # Map local_idx to (file_idx, window_idx)
        file_idx = local_idx // self.n_windows
        window_idx = local_idx % self.n_windows
        
        # Get the specific file
        if file_idx >= len(files):
            file_idx = file_idx % len(files) if files else 0
        file_path = files[file_idx] if files else None
        
        if file_path is None:
            raise RuntimeError(f"No files found for patient {pid}")
        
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
        
        # Min-max normalization (matching MELP approach)
        if self.standardize:
            # Clip to [-4, 4] range first
            x = np.clip(x, -4.0, 4.0)
            # Min-max normalization per channel: map to [-4, 4] range
            x_min = x.min(axis=0, keepdims=True)
            x_max = x.max(axis=0, keepdims=True)
            span = x_max - x_min
            # Handle flat signals (span < 1e-6)
            scale = np.where(span < 1e-6, 0.0, 8.0 / np.maximum(span, 1e-10))
            offset = np.where(span < 1e-6, 0.0, x_min)
            x = (x - offset) * scale - 4.0
            # Set flat channels to zero
            flat_mask = span < 1e-6
            if np.any(flat_mask):
                x[:, flat_mask[0]] = 0.0
        
        # Create patches
        x_patches = self._create_patches(x)  # [num_patch, 3, patch_len]
        x_tensor = torch.FloatTensor(x_patches)
        
        # For masked autoencoding, return (input, target) where both are the same
        # The masking callback will handle masking the input
        return x_tensor, x_tensor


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
    
    # Use distributed patient-level sampler for DDP
    # Lightning will NOT auto-wrap because we're providing a sampler
    # Our sampler handles distribution across GPUs
    train_sampler = DistributedPatientShuffleSampler(
        train_dataset,
        shuffle=True,
        seed=42,
        drop_last=True,
    )
    
    train_loader = DataLoader(
        train_dataset,
        batch_size=batch_size,
        sampler=train_sampler,
        num_workers=num_workers,
        pin_memory=False,
        drop_last=True,
    )
    
    val_loader = DataLoader(
        val_dataset,
        batch_size=batch_size,
        shuffle=False,
        num_workers=num_workers,
        pin_memory=False,
    )
    
    return train_loader, val_loader, train_dataset, val_dataset
