from __future__ import annotations
from pathlib import Path
import numpy as np
import pandas as pd
import torch
from torch.utils.data import Dataset


class MyAccelDataset(Dataset):
    """
    Loads tri-axial accelerometer Parquet files for each participant.

    Directory structure:
        data_root/
            <patient_id>/
                NHANES_<patient_id>_<timestamp>.parquet

    Manifest CSV must contain: [patient_id, split]
    Each Parquet file is 10 minutes at 20Hz (12,000 samples).
    This dataset splits each file into 1-minute windows (1,200 samples each).
    """

    def __init__(
        self,
        manifest_csv: str | Path,
        data_root: str | Path,
        split: str = "train",
        fs: float = 20.0,
        target_fs: float | None = None,  # desired output sampling rate
        window_size: int = 1200,  # 1 minute at 20Hz
        standardize: bool = True,
        transforms=None,
    ):
        self.manifest = pd.read_csv(manifest_csv)
        if not {"patient_id", "split"}.issubset(self.manifest.columns):
            raise ValueError("Manifest must contain columns ['patient_id', 'split']")
        self.manifest = self.manifest[self.manifest["split"] == split]
        if self.manifest.empty:
            raise ValueError(f"No rows found for split '{split}' in {manifest_csv}")

        # Handle comma-separated paths for multiple data roots
        self.data_roots = [Path(p.strip()) for p in str(data_root).split(',')]
        self.fs = fs

        self.target_fs = target_fs if target_fs is not None else fs
        if self.fs % self.target_fs != 0:
            raise ValueError(
                f"target_fs ({self.target_fs}) must evenly divide native fs ({self.fs})."
            )
        self.downsample_factor = int(self.fs / self.target_fs)

        self.window_size = window_size
        self.standardize = standardize
        self.transforms = transforms
        
        # CACHING DISABLED: File cache to avoid re-reading same files
        # self.file_cache = {}
        # self.cache_hits = 0
        # self.cache_misses = 0

        # Build (patient_id, file_path, window_idx) tuples
        # Each 10-min file will be split into 10 separate 1-min windows
        self.samples: list[tuple[str, Path, int]] = []
        unique_pids: dict[str, int] = {}

        for _, row in self.manifest.iterrows():
            pid = str(row["patient_id"])
            
            # Search for patient in all data roots
            found_files = []
            for data_root in self.data_roots:
                pid_dir = data_root / pid
                if pid_dir.exists():
                    # Look for NHANES naming pattern
                    files = sorted(pid_dir.glob(f"NHANES_{pid}_*.parquet"))
                    if files:
                        found_files = files
                        break  # Found patient data, no need to check other roots
            
            if not found_files:
                continue  # Silently skip if no files found in any root

            if pid not in unique_pids:
                unique_pids[pid] = len(unique_pids)

            # Split each 10-min file into 10 separate 1-min windows
            for f in found_files:
                # Each 10-min file (12,000 samples) -> 10 windows of 1,200 samples
                n_windows = 10  # 10 minutes / 1 minute per window
                for window_idx in range(n_windows):
                    self.samples.append((pid, f, window_idx))

        if not self.samples:
            raise RuntimeError(
                f"No Parquet files found in any subfolders under {', '.join(str(r) for r in self.data_roots)}."
            )

        self._pid_map = unique_pids
        print(
            f"✅ Loaded {len(self.samples)} 1-min windows from "
            f"{len(self._pid_map)} participants for split '{split}' "
            f"(searched {len(self.data_roots)} data roots)."
            f"Native fs={self.fs}Hz, target fs={self.target_fs}Hz, "
            f"downsample_factor={self.downsample_factor}."
        )

    # ------------------------------------------------------------------
    def __len__(self):
        return len(self.samples)

    # ------------------------------------------------------------------
    def _select_xyz(self, df: pd.DataFrame) -> np.ndarray:
        """Return array [T, 3] of X/Y/Z columns or first 3 numeric columns."""
        cols = [c for c in df.columns if c.upper() in {"X", "Y", "Z"}]
        if len(cols) >= 3:
            ordered = [c for key in ("X", "Y", "Z") for c in cols if c.upper() == key]
            return df[ordered[:3]].to_numpy(dtype=np.float32)

        if df.shape[1] < 3:
            raise ValueError(f"Expected ≥3 columns in accelerometer file: {df.columns}")
        return df.iloc[:, :3].to_numpy(dtype=np.float32)

    # ------------------------------------------------------------------
    # CACHING DISABLED: Cached loading methods
    # def _load_file_cached(self, file_path: Path) -> np.ndarray:
    #     """Load a single file with caching"""
    #     file_str = str(file_path)
    #     if file_str in self.file_cache:
    #         self.cache_hits += 1
    #         return self.file_cache[file_str]
    #     
    #     self.cache_misses += 1
    #     df = pd.read_parquet(file_path)
    #     x = self._select_xyz(df)
    #     
    #     # Cache the file (limit cache size to avoid OOM)
    #     # Each 10-min file is ~12k samples × 3 channels × 4 bytes = ~144KB
    #     if len(self.file_cache) < 100000:  # Cache up to 100k files (~14GB RAM)
    #         self.file_cache[file_str] = x
    #     
    #     return x
    # 
    # def get_cache_stats(self):
    #     """Return cache statistics"""
    #     total_accesses = self.cache_hits + self.cache_misses
    #     hit_rate = self.cache_hits / total_accesses if total_accesses > 0 else 0
    #     return {
    #         'cache_size': len(self.file_cache),
    #         'cache_hits': self.cache_hits,
    #         'cache_misses': self.cache_misses,
    #         'hit_rate': hit_rate
    #     }

    # ------------------------------------------------------------------
    def __getitem__(self, idx: int):
        pid, file_path, window_idx = self.samples[idx]
        pid_idx = self._pid_map[pid]

        # NO CACHING: Load file directly each time to avoid memory overhead
        try:
            df = pd.read_parquet(file_path)
            x = self._select_xyz(df)
        except (OSError, Exception) as e:
            # Handle corrupted parquet files
            print(f"Warning: Failed to read {file_path}: {e}. Returning zeros.")
            x = np.zeros((self.window_size * 10, 3), dtype=np.float32)  # 10-min file
        
        # CACHING VERSION (commented out):
        # x = self._load_file_cached(file_path)
        
        # Extract the 1-minute window (window_size samples at native fs) from the 10-minute file
        start_idx = window_idx * self.window_size
        end_idx = start_idx + self.window_size
        x = x[start_idx:end_idx, :]  # shape: (1200, 3)
        
        # Pad if needed (shouldn't happen with properly formatted 10-min files)
        if len(x) < self.window_size:
            pad_len = self.window_size - len(x)
            x = np.pad(x, ((0, pad_len), (0, 0)), mode='edge')

        # Downsample from native fs -> target_fs (e.g., 20Hz -> 5Hz with factor 4)
        if self.downsample_factor > 1:
            x = x[::self.downsample_factor, :]

        if self.standardize:
            x = np.clip(x, -4.0, 4.0)
            x_min = x.min(axis=0, keepdims=True)
            x_max = x.max(axis=0, keepdims=True)
            span = x_max - x_min
            scale = np.where(span < 1e-6, 0.0, 8.0 / np.maximum(span, 1e-10))
            offset = np.where(span < 1e-6, 0.0, x_min)
            x = (x - offset) * scale - 4.0
            flat_mask = span < 1e-6
            if np.any(flat_mask):
                x[:, flat_mask[0]] = 0.0

        x = torch.from_numpy(x.T.copy())  # [3, T]
        if self.transforms:
            x = self.transforms(x)

        if not torch.is_tensor(x):
            raise TypeError("Transforms must return a torch.Tensor.")

        if x.dim() == 2:
            patient_ids = torch.tensor([pid_idx], dtype=torch.long)
        elif x.dim() == 3:
            patient_ids = torch.full((x.size(0),), pid_idx, dtype=torch.long)
        else:
            raise ValueError(
                "Transforms must return a 2D tensor [leads, time] or "
                "a 3D tensor [num_views, leads, time]."
            )

        return {
            "id": f"{file_path.stem}_win{window_idx}",
            "patient_id": patient_ids,
            "ecg": x,  # MELP expects this key
        }
