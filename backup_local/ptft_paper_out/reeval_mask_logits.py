#!/usr/bin/env python3
"""Re-score saved paper FT checkpoints with selected class logits removed.

Does not retrain. Rebuilds the test batch the same way as training
(real_only, seed 0) and checks that the unmasked argmax reproduces the
stored f1_macro before reporting the masked score.
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

import numpy as np
import torch
import torch.nn as nn
from sklearn.metrics import confusion_matrix, f1_score

REPO = Path("/projects/besp/miralemzhang/SensorSim-multistream")
PKG = Path("/work/hdd/bgbj/miralemzhang/multistream-scratch")
for p in (str(REPO), str(PKG)):
    if p not in sys.path:
        sys.path.insert(0, p)

from ts_ssl.eval.multistream_datasets import DATASET_SPECS, _load_real_split
from ts_ssl_scratch.classifier import EarlyFusionScratchClassifier
from ts_ssl_scratch.registry import build_scratch_encoder

OUT = Path("/work/nvme/besp/miralemzhang/ptft_paper_out")
PPDA = "/work/hdd/besp/miralemzhang/joint_pool_auto/paper/ppda"
HML = "/work/hdd/besp/miralemzhang/joint_pool_auto/paper/hml"
REAL = "/projects/besp/miralemzhang/UniMTS_orig_eval/UniMTS_data"

JOBS = [
    ("har70plus", "attend", k, (2, 3))
    for k in ("1", "2", "5", "10", "20", "full")
] + [
    ("har70plus", "transformer", k, (2, 3))
    for k in ("1", "2", "5", "10", "20", "full")
] + [
    ("shoaib", "resnet1d", k, (6,))
    for k in ("1", "2", "5", "10", "20", "full")
]


def test_xy(dataset_name: str):
    spec = DATASET_SPECS[dataset_name]
    x, y = _load_real_split(spec, REAL, "test", "g")
    return x, y, list(spec.class_names)


def load_model(run_dir: Path, device: torch.device):
    ck = torch.load(run_dir / "best_joint_model.pt", map_location=device, weights_only=False)
    scratch = ck["resolved_config"]["multistream"]["scratch"]
    k = len(ck["stream_names"])
    encoder = build_scratch_encoder(scratch["model"], 3 * k, 200, scratch.get("params"))
    model = EarlyFusionScratchClassifier(
        encoder,
        ck["stream_names"],
        int(ck["num_classes"]),
        expected_channels=3,
        expected_samples=200,
    ).to(device)
    dim = int(ck["fusion_embedding_dim"])
    model.head = nn.Linear(dim, int(ck["num_classes"])).to(device)
    model.load_state_dict(ck["model_state_dict"], strict=True)
    model.eval()
    return model


def f1_of(y, pred):
    return float(f1_score(y, pred, average="macro", zero_division=0))


def main():
    device = torch.device("cuda" if torch.cuda.is_available() else "cpu")
    print("device", device.type, torch.cuda.get_device_name(0) if device.type == "cuda" else "cpu")
    cache = {}
    rows = []
    for ds, model_name, k, mask in JOBS:
        method = {
            ("har70plus", "transformer", "1"): "keep-head",
            ("har70plus", "transformer", "20"): "keep+disc",
            ("har70plus", "transformer", "full"): "disc-lr",
        }.get((ds, model_name, k), "vanilla")
        run = OUT / "ft" / f"{ds}_{model_name}_k{k}_{method}"
        meta = json.loads((run / "metadata.json").read_text())
        stored = float(meta["metrics"]["f1_macro"])
        if ds not in cache:
            x, y, names = test_xy("har70plus" if ds == "har70plus" else "Shoaib")
            cache[ds] = (x, y, names)
            print(f"[data] {ds} test={len(y)} hist={np.bincount(y.numpy(), minlength=7).tolist()} names={names}")
        x, y, names = cache[ds]
        model = load_model(run, device)
        logits = []
        with torch.no_grad():
            for i in range(0, len(x), 128):
                logits.append(model(x[i : i + 128].to(device)).cpu())
        logits = torch.cat(logits)
        pred = logits.argmax(dim=1).numpy()
        y_np = y.numpy()
        raw = f1_of(y_np, pred)
        saved_cm = np.loadtxt(run / "confusion_matrix.csv", delimiter=",")
        cm = confusion_matrix(y_np, pred, labels=list(range(logits.shape[1])))
        n_diff = int(np.abs(cm - saved_cm).sum())
        # CPU matmul can flip a near-tie versus the original GH200 argmax.
        # More than two windows means the test batch or the weights do not match.
        if n_diff > 4:
            raise SystemExit(
                f"unmasked confusion mismatch {run.name}: cell_L1={n_diff} "
                f"recomputed {raw:.6f} stored {stored:.6f}"
            )
        masked = logits.clone()
        masked[:, list(mask)] = -1.0e4
        pred_m = masked.argmax(dim=1).numpy()
        new = f1_of(y_np, pred_m)
        leaked = int(sum(int((pred_m == c).sum()) for c in mask))
        if leaked:
            raise SystemExit(f"mask failed {run.name}: still predicted {leaked}")
        before = {int(c): int((pred == c).sum()) for c in mask}
        rows.append({
            "dataset": ds,
            "model": model_name,
            "k": k,
            "method": method,
            "stored_f1": stored,
            "recomputed_f1": raw,
            "cm_l1": n_diff,
            "masked_f1": new,
            "delta": new - stored,
            "masked_classes": list(mask),
            "pred_before": before,
        })
        print(
            f"{ds:10} {model_name:12} k={k:4} {method:10} stored={stored:.4f} "
            f"re={raw:.4f} cmL1={n_diff} masked={new:.4f} d={new-stored:+.4f} before={before}"
        )
    dest = OUT / "mask_logits_eval.json"
    dest.write_text(json.dumps(rows, indent=2) + "\n")
    print("wrote", dest)


if __name__ == "__main__":
    main()
