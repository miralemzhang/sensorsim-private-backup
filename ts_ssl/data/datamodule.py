from __future__ import annotations

from pathlib import Path
from typing import Any, Dict, Optional

import torch
from torch.utils.data import DataLoader, random_split

try:
    import pytorch_lightning as pl
except ImportError as e:  # pragma: no cover
    raise ImportError(
        "pytorch_lightning is required. Install it in your environment (e.g., `pip install pytorch-lightning`)."
    ) from e

from .accel_dataset import AccelWindowDataset


class UnifiedDataModule(pl.LightningDataModule):
    """Shared DataModule used by all methods.

    This is intentionally *minimal* at first, focusing on:
      - consistent shapes ([B, C, T])
      - windowing + stride
      - axis reduction (3->1)

    Resampling and time/freq representations will be layered in next.
    """

    def __init__(
        self,
        data_root: str | Path,
        batch_size: int = 64,
        val_split: float = 0.1,
        train_subsample_ratio: float = 1.0,
        num_workers: int = 4,
        pin_memory: bool = True,
        seed: int = 42,
        file_extension: str = ".parquet",
        input_format: str = "CT",
        parquet_columns: Optional[list[str]] = None,
        max_files: Optional[int] = None,
        # windowing
        window_sec: Optional[float] = None,
        hz: float = 20.0,
        native_hz: float = 20.0,
        file_duration_sec: int = 600,
        assume_fixed_duration: bool = True,
        tolerate_bad_files: bool = True,
        bad_file_max_retries: int = 20,
        cache_last_file: bool = True,
        window_size: Optional[int] = None,
        stride_sec: Optional[float] = None,
        stride: Optional[int] = None,
        # axes
        axes: int = 3,
        axis_reduce: str = "l2",
        return_id: bool = False,
    ):
        super().__init__()
        self.data_root = Path(data_root)
        self.batch_size = int(batch_size)
        self.val_split = float(val_split)
        self.train_subsample_ratio = float(train_subsample_ratio)
        self.num_workers = int(num_workers)
        self.pin_memory = bool(pin_memory)
        self.seed = int(seed)
        self.file_extension = file_extension
        self.input_format = input_format
        self.parquet_columns = parquet_columns
        self.max_files = max_files
        self.hz = hz
        self.native_hz = native_hz
        self.file_duration_sec = int(file_duration_sec)
        self.assume_fixed_duration = bool(assume_fixed_duration)
        self.tolerate_bad_files = bool(tolerate_bad_files)
        self.bad_file_max_retries = int(bad_file_max_retries)
        self.cache_last_file = bool(cache_last_file)

        # Resolve window_size/stride in timesteps.
        if window_size is None:
            if window_sec is None:
                raise ValueError("Provide either window_size (timesteps) or window_sec + hz")
            window_size = int(round(float(window_sec) * self.hz))
        if stride is None:
            if stride_sec is not None:
                stride = int(round(float(stride_sec) * self.hz))
            else:
                stride = int(window_size)

        self.window_size = int(window_size)
        self.stride = int(stride)
        self.axes = int(axes)
        self.axis_reduce = axis_reduce
        self.return_id = bool(return_id)

        self.train_dataset = None
        self.val_dataset = None

    def setup(self, stage: Optional[str] = None) -> None:
        if self.train_dataset is not None:
            return

        full = AccelWindowDataset(
            data_root=self.data_root,
            file_extension=self.file_extension,
            input_format=self.input_format,
            parquet_columns=self.parquet_columns,
            max_files=self.max_files,
            window_size=self.window_size,
            stride=self.stride,
            hz=self.hz,
            native_hz=self.native_hz,
            file_duration_sec=self.file_duration_sec,
            assume_fixed_duration=self.assume_fixed_duration,
            tolerate_bad_files=self.tolerate_bad_files,
            bad_file_max_retries=self.bad_file_max_retries,
            cache_last_file=self.cache_last_file,
            axes=self.axes,
            axis_reduce=self.axis_reduce,  # type: ignore[arg-type]
        )

        total = len(full)
        val_size = int(total * self.val_split)
        train_size = total - val_size

        g = torch.Generator().manual_seed(self.seed)
        self.train_dataset, self.val_dataset = random_split(full, [train_size, val_size], generator=g)

        # Optionally subsample the training set (useful for quick experiments).
        if self.train_subsample_ratio < 1.0:
            if not (0.0 < self.train_subsample_ratio <= 1.0):
                raise ValueError(f"train_subsample_ratio must be in (0,1], got {self.train_subsample_ratio}")
            n_keep = max(1, int(round(len(self.train_dataset) * self.train_subsample_ratio)))
            # Deterministic subsample using the same seed as the split.
            idx = torch.randperm(len(self.train_dataset), generator=g)[:n_keep].tolist()
            self.train_dataset = torch.utils.data.Subset(self.train_dataset, idx)

    def train_dataloader(self) -> DataLoader:
        return DataLoader(
            self.train_dataset,
            batch_size=self.batch_size,
            shuffle=True,
            num_workers=self.num_workers,
            pin_memory=self.pin_memory,
            drop_last=True,
            collate_fn=self._collate,
        )

    def val_dataloader(self) -> Optional[DataLoader]:
        if self.val_dataset is None or len(self.val_dataset) == 0:
            return None
        return DataLoader(
            self.val_dataset,
            batch_size=self.batch_size,
            shuffle=False,
            num_workers=self.num_workers,
            pin_memory=self.pin_memory,
            drop_last=False,
            collate_fn=self._collate,
        )

    @staticmethod
    def _collate(batch):
        # batch: list[[C, T]] -> [B, C, T]
        return torch.stack(batch).float()

    def describe(self) -> Dict[str, Any]:
        return {
            "data_root": str(self.data_root),
            "file_extension": self.file_extension,
            "hz": self.hz,
            "file_duration_sec": self.file_duration_sec,
            "assume_fixed_duration": self.assume_fixed_duration,
            "window_size": self.window_size,
            "stride": self.stride,
            "axes": self.axes,
            "axis_reduce": self.axis_reduce,
            "batch_size": self.batch_size,
        }
