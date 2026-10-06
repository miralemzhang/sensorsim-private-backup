"""Report raw IMU ranges without changing the training inputs."""
from __future__ import annotations

import argparse
import json
import random
from pathlib import Path

import numpy as np

from .data import GRAVITY_STANDARD, IDENTITY_ROOT, SIM_ROOT, load_train_index, read_split_ids


def summarize(paths: list[Path]) -> dict:
    arrays = [np.load(path) for path in paths]
    for path, array in zip(paths, arrays):
        if array.shape != (200, 22, 6) or array.dtype != np.float32:
            raise ValueError(f"{path}: invalid shape/dtype {array.shape} {array.dtype}")
        if not np.isfinite(array).all():
            raise ValueError(f"{path}: non-finite values")
    merged = np.concatenate(arrays, axis=0)
    acc = merged[:, :, :3]
    gyro = merged[:, :, 3:]
    percentiles = (0, 1, 50, 99, 100)
    return {
        "num_clips": len(paths),
        "acc_m_s2": {
            f"p{p}": float(v) for p, v in zip(percentiles, np.percentile(acc, percentiles))
        },
        "acc_g": {
            f"p{p}": float(v)
            for p, v in zip(percentiles, np.percentile(acc / GRAVITY_STANDARD, percentiles))
        },
        "gyro_rad_s": {
            f"p{p}": float(v) for p, v in zip(percentiles, np.percentile(gyro, percentiles))
        },
    }


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--sample-size", type=int, default=256)
    parser.add_argument("--seed", type=int, default=1234)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    rng = random.Random(args.seed)

    train_index = load_train_index()
    train_ids = list(train_index["clips"])
    selected_train = rng.sample(train_ids, min(args.sample_size, len(train_ids)))
    train_paths = []
    for clip_id in selected_train:
        draw = rng.randrange(30)
        stream_index = train_index["clips"][clip_id][draw]
        train_paths.append(SIM_ROOT / "sim" / f"{stream_index}.npy")

    result = {"seed": args.seed, "sample_size": args.sample_size}
    result["train_random_draws"] = summarize(train_paths)
    for split in ("val", "test"):
        ids = read_split_ids(split)
        selected = rng.sample(ids, min(args.sample_size, len(ids)))
        result[f"{split}_identity"] = summarize(
            [IDENTITY_ROOT / split / f"{clip_id}.npy" for clip_id in selected]
        )
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(result, indent=2) + "\n")
    print(json.dumps(result, indent=2))


if __name__ == "__main__":
    main()
