"""Validate and summarize the ten-configuration smoke grid."""
from __future__ import annotations

import argparse
import json
import math
from pathlib import Path

from .models import BACKBONE_PARAMS


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--root", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()

    rows = []
    failures = []
    for backbone in BACKBONE_PARAMS:
        for modality in ("acc", "accgyro"):
            run_dir = args.root / f"{backbone}_{modality}"
            metrics_path = run_dir / "metrics.jsonl"
            if not metrics_path.exists():
                failures.append(f"{backbone}/{modality}: missing metrics.jsonl")
                continue
            records = [json.loads(line) for line in metrics_path.read_text().splitlines() if line]
            if len(records) < 3:
                failures.append(f"{backbone}/{modality}: only {len(records)} epochs")
                continue
            temperatures = [record["val"]["temperature"] for record in records]
            if not all(math.isfinite(value) and value > 0 for value in temperatures):
                failures.append(f"{backbone}/{modality}: invalid temperature {temperatures}")
            if not (run_dir / "best_val_loss.pt").exists() or not (run_dir / "last.pt").exists():
                failures.append(f"{backbone}/{modality}: missing checkpoint")
            rows.append(
                {
                    "backbone": backbone,
                    "modality": modality,
                    "epochs": len(records),
                    "train_loss_initial": records[0]["train_loss"],
                    "train_loss_final": records[-1]["train_loss"],
                    "val_loss_initial": records[0]["val"]["loss"],
                    "val_loss_final": records[-1]["val"]["loss"],
                    "temperature_initial": temperatures[0],
                    "temperature_final": temperatures[-1],
                    "peak_memory_gib": max(record["peak_memory_gib"] for record in records),
                    "mean_epoch_seconds": sum(record["seconds"] for record in records)
                    / len(records),
                }
            )
    summary = {"num_runs": len(rows), "failures": failures, "runs": rows}
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(summary, indent=2) + "\n")
    print(json.dumps(summary, indent=2))
    if failures or len(rows) != 10:
        raise RuntimeError("Smoke summary validation failed")


if __name__ == "__main__":
    main()
