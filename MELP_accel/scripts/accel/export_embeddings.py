"""Export accelerometer encoder embeddings from a trained ECG-FM model."""
from __future__ import annotations
import argparse
from pathlib import Path
import numpy as np
import torch
from torch.utils.data import DataLoader

from melp.datasets.my_accel import MyAccelDataset
from melp.models.ecgfm_accel import ECGFMAccel


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Export accelerometer embeddings using ECG-FM.")
    parser.add_argument("--split", type=str, default="val", choices=["train", "val", "test"])
    parser.add_argument("--batch-size", type=int, default=64)
    parser.add_argument("--num-workers", type=int, default=8)
    parser.add_argument("--root", type=Path, required=True)
    parser.add_argument("--manifest", type=Path, required=True)
    parser.add_argument("--checkpoint", type=Path, required=True)
    parser.add_argument("--output", type=Path, default=Path("accel_embeddings.npy"))
    parser.add_argument("--normalize", action="store_true", help="L2-normalize embeddings before saving.")
    return parser.parse_args()


def main():
    args = parse_args()

    device = torch.device("cuda" if torch.cuda.is_available() else "cpu")
    model = ECGFMAccel.load_from_checkpoint(args.checkpoint, map_location=device)
    model.eval().to(device)

    # Each parquet = one full-hour example
    ds = MyAccelDataset(
        manifest_csv=args.manifest,
        data_root=args.root,
        split=args.split,
        standardize=True,
    )
    dl = DataLoader(
        ds,
        batch_size=args.batch_size,
        num_workers=args.num_workers,
        pin_memory=(device.type == "cuda"),
    )

    outs = []
    with torch.no_grad():
        for batch in dl:
            x = batch["ecg"].to(device)           # [B, 3, 9000]
            feats = model(x)["features"]          # encoder features
            if args.normalize:
                feats = torch.nn.functional.normalize(feats, dim=-1)
            outs.append(feats.cpu().numpy())

    arr = np.concatenate(outs, axis=0)
    args.output.parent.mkdir(parents=True, exist_ok=True)
    np.save(args.output, arr)
    print(f"✅ Saved embeddings to {args.output} with shape {arr.shape}")


if __name__ == "__main__":
    main()