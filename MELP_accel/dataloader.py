from __future__ import annotations
from pathlib import Path
from typing import Dict
from torch.utils.data import DataLoader
from melp.datasets.my_accel import MyAccelDataset

__all__ = ["create_dataset", "create_dataloader", "create_all_dataloaders"]


def create_dataset(
    split: str,
    *,
    data_root: str | Path,
    manifest_csv: str | Path,
    fs: float = 20.0,  # Changed from 10.0 to 20.0 Hz for NHANES
    window_size: int = 1200,  # 1 minute at 20Hz
    standardize: bool = True,
    transforms=None,
) -> MyAccelDataset:
    """
    Instantiate MyAccelDataset for the requested split.
    """
    return MyAccelDataset(
        manifest_csv=manifest_csv,
        data_root=data_root,
        split=split,
        fs=fs,
        window_size=window_size,
        standardize=standardize,
        transforms=transforms,
    )


def create_dataloader(
    split: str,
    *,
    data_root: str | Path,
    manifest_csv: str | Path,
    batch_size: int = 64,
    num_workers: int = 4,
    fs: float = 20.0,  # Changed from 10.0 to 20.0 Hz
    window_size: int = 1200,  # 1 minute at 20Hz
    standardize: bool = True,
    transforms=None,
    drop_last: bool | None = None,
) -> DataLoader:
    """
    Build a single DataLoader for the requested split.
    """
    dataset = create_dataset(
        split=split,
        data_root=data_root,
        manifest_csv=manifest_csv,
        fs=fs,
        window_size=window_size,
        standardize=standardize,
        transforms=transforms,
    )

    shuffle = split == "train"
    if drop_last is None:
        drop_last = split == "train"

    return DataLoader(
        dataset,
        batch_size=batch_size,
        shuffle=shuffle,
        num_workers=num_workers,
        pin_memory=True,
        drop_last=drop_last,
    )


def create_all_dataloaders(
    *,
    data_root: str | Path,
    manifest_csv: str | Path,
    batch_size: int = 64,
    num_workers: int = 4,
    fs: float = 20.0,  # Changed from 10.0 to 20.0 Hz
    window_size: int = 1200,  # 1 minute at 20Hz
    standardize: bool = True,
    transforms=None,
) -> Dict[str, DataLoader]:
    """
    Convenience helper returning {"train": ..., "val": ..., "test": ...}.
    Mirrors the splits exposed by AccelPretrainDataModule.
    """
    loaders = {}
    for split in ("train", "val", "test"):
        loaders[split] = create_dataloader(
            split=split,
            data_root=data_root,
            manifest_csv=manifest_csv,
            batch_size=batch_size,
            num_workers=num_workers,
            fs=fs,
            window_size=window_size,
            standardize=standardize,
            transforms=transforms,
        )
    return loaders