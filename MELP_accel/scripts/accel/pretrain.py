"""Pretrain the ECG-FM encoder on accelerometer data with contrastive learning."""
from __future__ import annotations

import argparse
import datetime
import warnings
import wandb

from pathlib import Path

import numpy as np
import torch
from lightning import Trainer, seed_everything
from lightning.pytorch.callbacks import ModelCheckpoint, LearningRateMonitor
from lightning.pytorch.loggers import CSVLogger, WandbLogger


from src.melp.datasets.accel_datamodule import AccelPretrainDataModule
from src.melp.models.ecgfm_accel import ECGFMAccel
from melp.models.ar_model import ARGRU

warnings.filterwarnings("ignore", category=FutureWarning)
warnings.filterwarnings("ignore", category=RuntimeWarning, message="divide by zero encountered")


class ContrastiveTwoCrop:
    """Generate two augmented temporal views for contrastive SSL."""

    def __init__(
        self,
        crop_size: int | None = None,
        jitter_max: int = 0,
        mask_prob: float = 0.0,
        mask_width: int = 0,
        mask_count: int = 1,
        channel_mask_prob: float = 0.0,  # NEW: probability to mask entire channel (X/Y/Z)
        timestamp_mask_prob: float = 0.0,  # NEW: probability to mask random timestamps
        timestamp_mask_ratio: float = 0.15,  # NEW: ratio of timestamps to mask
    ):
        self.crop_size = crop_size
        self.jitter_max = max(0, jitter_max)
        self.mask_prob = max(0.0, mask_prob)
        self.mask_width = max(0, mask_width)
        self.mask_count = max(1, mask_count)
        self.channel_mask_prob = max(0.0, channel_mask_prob)
        self.timestamp_mask_prob = max(0.0, timestamp_mask_prob)
        self.timestamp_mask_ratio = max(0.0, min(1.0, timestamp_mask_ratio))

    def _sample(self, x: torch.Tensor) -> torch.Tensor:
        if self.crop_size is None or self.crop_size >= x.size(-1):
            return x.clone()

        max_start = x.size(-1) - self.crop_size
        start = torch.randint(0, max_start + 1, (1,), device=x.device).item()
        end = start + self.crop_size
        return x[..., start:end].clone()

    def _temporal_jitter(self, x: torch.Tensor) -> torch.Tensor:
        if self.jitter_max <= 0:
            return x
        shift = torch.randint(0, (2 * self.jitter_max) + 1, (1,), device=x.device).item()
        shift -= self.jitter_max
        if shift == 0:
            return x
        return torch.roll(x, shifts=shift, dims=-1)

    def _time_mask(self, x: torch.Tensor) -> torch.Tensor:
        if self.mask_prob <= 0.0 or self.mask_width <= 0:
            return x

        T = x.size(-1)
        effective_width = min(self.mask_width, T)
        if effective_width <= 0:
            return x

        x = x.clone()
        max_start = max(1, T - effective_width + 1)
        for _ in range(self.mask_count):
            if torch.rand(1).item() > self.mask_prob:
                continue
            start = torch.randint(0, max_start, (1,), device=x.device).item()
            end = min(T, start + effective_width)
            x[..., start:end] = 0
        return x
    
    def _channel_mask(self, x: torch.Tensor) -> torch.Tensor:
        """Randomly mask one entire channel (X, Y, or Z axis)"""
        if self.channel_mask_prob <= 0.0:
            return x
        
        if torch.rand(1).item() <= self.channel_mask_prob:
            x = x.clone()
            # Randomly select one of the 3 channels (X=0, Y=1, Z=2)
            channel_to_mask = torch.randint(0, 3, (1,), device=x.device).item()
            x[channel_to_mask, :] = 0
        
        return x
    
    def _timestamp_mask(self, x: torch.Tensor) -> torch.Tensor:
        """Randomly mask individual timestamps across all channels"""
        if self.timestamp_mask_prob <= 0.0:
            return x
        
        if torch.rand(1).item() <= self.timestamp_mask_prob:
            x = x.clone()
            T = x.size(-1)
            num_mask = int(T * self.timestamp_mask_ratio)
            
            if num_mask > 0:
                # Randomly select timestamps to mask
                mask_indices = torch.randperm(T, device=x.device)[:num_mask]
                x[:, mask_indices] = 0
        
        return x

    def _augment(self, x: torch.Tensor) -> torch.Tensor:
        view = self._sample(x)
        view = self._temporal_jitter(view)
        view = self._time_mask(view)
        view = self._channel_mask(view)  # NEW
        view = self._timestamp_mask(view)  # NEW
        return view

    def __call__(self, x: torch.Tensor) -> torch.Tensor:
        if x.dim() != 2:
            raise ValueError("ContrastiveTwoCrop expects input shaped [leads, time].")
        view_a = self._augment(x)
        view_b = self._augment(x)
        return torch.stack([view_a, view_b], dim=0)


# ============================================================
# Argument parsing
# ============================================================
def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Accelerometer contrastive pretraining using ECG-FM.")

    # --- Data and IO ---
    parser.add_argument("--data-root", type=Path, required=True,
                        help="Directory containing per-patient subfolders with accelerometer parquet files.")
    parser.add_argument("--manifest", type=Path, required=True,
                        help="Manifest CSV with columns: patient_id, split.")
    parser.add_argument("--output-dir", type=Path, default=Path("logs/accel_pretrain"),
                        help="Base directory for checkpoints and logs.")

    # --- Training configuration ---
    parser.add_argument("--model", type=str, default="contrastive", choices=["contrastive", "ar_gru"])
    parser.add_argument("--batch-size", type=int, default=128)
    parser.add_argument("--num-workers", type=int, default=4)
    parser.add_argument("--max-epochs", type=int, default=50)
    parser.add_argument("--devices", type=int, default=1)
    parser.add_argument("--lr", type=float, default=2e-4)
    parser.add_argument("--seed", type=int, default=42)
    parser.add_argument("--precision", choices=["16", "32", "bf16"], default="32")
    parser.add_argument("--fs", type=float, default=20.0)
    parser.add_argument("--target_fs", type=float, default=20.0)
    parser.add_argument("--ssl-crop-size", type=int, default=None,
                        help="Temporal length (in samples) for each SSL view. "
                             "Defaults to full length if omitted.")
    parser.add_argument("--ssl-jitter-max", type=int, default=0,
                        help="Maximum temporal shift (in samples) applied via torch.roll.")
    parser.add_argument("--ssl-mask-prob", type=float, default=0.0,
                        help="Probability per mask to zero a contiguous temporal span.")
    parser.add_argument("--ssl-mask-width", type=int, default=0,
                        help="Width (in samples) for each temporal mask.")
    parser.add_argument("--ssl-mask-count", type=int, default=1,
                        help="Number of mask attempts per view.")
    parser.add_argument("--ssl-channel-mask-prob", type=float, default=0.0,
                        help="Probability to mask entire channel (X/Y/Z axis).")
    parser.add_argument("--ssl-timestamp-mask-prob", type=float, default=0.0,
                        help="Probability to mask random timestamps.")
    parser.add_argument("--ssl-timestamp-mask-ratio", type=float, default=0.15,
                        help="Ratio of timestamps to mask when timestamp masking is applied.")

    # --- Model ---
    parser.add_argument("--model-size", choices=["tiny", "small", "base", "large"], default="small")
    parser.add_argument("--conv-feature-layers", type=str, default=None, help="Optional python-list string describing conv feature layers, " "e.g. '[(256, 10, 5), (256, 3, 2)]'.")

    return parser.parse_args()


# ============================================================
# Main training loop
# ============================================================
def main() -> None:
    args = parse_args()

    # ---- Reproducibility ----
    seed_everything(args.seed, workers=True)
    np.random.seed(args.seed)
    torch.manual_seed(args.seed)
    if torch.cuda.is_available():
        torch.cuda.manual_seed_all(args.seed)

    # ---- Data ----
    ssl_transform = ContrastiveTwoCrop(
        crop_size=args.ssl_crop_size,
        jitter_max=args.ssl_jitter_max,
        mask_prob=args.ssl_mask_prob,
        mask_width=args.ssl_mask_width,
        mask_count=args.ssl_mask_count,
        channel_mask_prob=args.ssl_channel_mask_prob,
        timestamp_mask_prob=args.ssl_timestamp_mask_prob,
        timestamp_mask_ratio=args.ssl_timestamp_mask_ratio,
    )
    datamodule = AccelPretrainDataModule(
        data_root=args.data_root,
        manifest_csv=args.manifest,
        batch_size=args.batch_size,
        num_workers=args.num_workers,
        fs=args.fs,
        target_fs=args.target_fs,
        transforms=ssl_transform,
    )

    # ---- Model ----
    if args.model == "contrastive":
        model = ECGFMAccel(
            model_size=args.model_size,
            lr=args.lr,
            max_epochs=args.max_epochs,
            num_leads=3,
            conv_feature_layers=args.conv_feature_layers,    
        )
    elif args.model == "ar_gru":
        model = ARGRU(
            in_channels=3,
            hidden_size=128,
            lr=args.lr,
        )
    else:
        print(f"Unsupported model: {args.model}")
        exit()

    # ---- Logging and checkpoints ----
    timestamp = datetime.datetime.now().strftime("%Y%m%d_%H%M%S")
    run_name = f"accel_{args.model}_1min_bs512_{timestamp}"
    ckpt_dir = Path(args.output_dir) / run_name / "checkpoints"
    ckpt_dir.mkdir(parents=True, exist_ok=True)
    
    wandb_logger = WandbLogger(project="accel_pretrain", name=run_name)
    wandb_logger.log_hyperparams(vars(args))

    callbacks = [
        LearningRateMonitor(logging_interval="step"),
        ModelCheckpoint(
            dirpath=str(ckpt_dir),
            filename="melp-{epoch:02d}-{step:06d}",
            every_n_train_steps=500,
            save_top_k=-1,
        ),
    ]

    # ---- GPU setup ----
    accelerator = "gpu" if torch.cuda.is_available() else "cpu"
    precision_map = {"16": "16-mixed", "bf16": "bf16-mixed", "32": "32"}
    precision_choice = precision_map[args.precision]

    print(f"[INFO] CUDA available: {torch.cuda.is_available()}")
    print(f"[INFO] GPUs detected: {torch.cuda.device_count()}")
    if torch.cuda.is_available():
        print(f"[INFO] GPU 0: {torch.cuda.get_device_name(0)}")

    # ---- Trainer ----
    trainer = Trainer(
        enable_progress_bar=True,
        log_every_n_steps=5,
        accelerator=accelerator,
        devices=args.devices,
        strategy="auto",
        max_epochs=args.max_epochs,
        precision=precision_choice,
        callbacks=callbacks,
        logger=[CSVLogger(save_dir=str(args.output_dir), name="csv_logs"), wandb_logger],
    )

    # ---- Train ----
    print(f"[INFO] Starting training run: {run_name}")
    trainer.fit(model, datamodule=datamodule)
    print(f"[INFO] Training completed successfully at {datetime.datetime.now().strftime('%Y-%m-%d %H:%M:%S')}")


if __name__ == "__main__":
    main()
