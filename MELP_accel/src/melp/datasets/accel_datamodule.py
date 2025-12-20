from lightning import LightningDataModule
from torch.utils.data import DataLoader
from melp.datasets.my_accel import MyAccelDataset

class AccelPretrainDataModule(LightningDataModule):
    """
    Lightning DataModule for accelerometer pretraining.
    Handles creation of train, val, and test dataloaders from the manifest file.
    """

    def __init__(
        self,
        manifest_csv,
        data_root,
        batch_size=128,
        num_workers=8,
        fs=20.0,  # Changed from 10.0 to 20.0 Hz
        target_fs=None,
        window_size=1200,  # 1 minute at 20Hz
        transforms=None,
        standardize=True,
    ):
        super().__init__()
        self.manifest_csv = manifest_csv
        self.data_root = data_root
        self.batch_size = batch_size
        self.num_workers = num_workers
        self.fs = fs
        self.target_fs = target_fs
        self.window_size = window_size
        self.transforms = transforms
        self.standardize = standardize

    # ----------------------------------------------------------
    # Helper to create dataset for any split
    # ----------------------------------------------------------
    def _dataset(self, split: str):
        return MyAccelDataset(
            manifest_csv=self.manifest_csv,
            data_root=self.data_root,
            split=split,
            fs=self.fs,
            target_fs=self.target_fs,
            window_size=self.window_size,
            standardize=self.standardize,
            transforms=self.transforms,
        )

    # ----------------------------------------------------------
    # DataLoaders
    # ----------------------------------------------------------
    def train_dataloader(self):
        ds = self._dataset("train")
        return DataLoader(
            ds,
            batch_size=self.batch_size,
            shuffle=True,
            num_workers=self.num_workers,
            pin_memory=True,
            drop_last=True,
            persistent_workers=True if self.num_workers > 0 else False,
        )

    def val_dataloader(self):
        ds = self._dataset("val")
        return DataLoader(
            ds,
            batch_size=self.batch_size,
            shuffle=False,
            num_workers=self.num_workers,
            pin_memory=True,
            persistent_workers=True if self.num_workers > 0 else False,
        )

    def test_dataloader(self):
        ds = self._dataset("test")
        return DataLoader(
            ds,
            batch_size=self.batch_size,
            shuffle=False,
            num_workers=self.num_workers,
            pin_memory=True,
        )