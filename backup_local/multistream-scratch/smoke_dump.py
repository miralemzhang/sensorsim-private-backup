"""Dump ONE multi-stream batch (same data the Inertia-1 pipeline consumes)
so the scratch-model smoke tests can consume it without re-loading the dataset.

Parametrized via env:
  MODE       real_only | sim_only | real_plus_sim   (default real_only)
  SIM_RATIO  float, used for real_plus_sim           (default 2.0)
  OUT        output npz path                          (default smoke_batch.npz)
"""
import os
import sys
import numpy as np

sys.path.insert(0, "/projects/besp/miralemzhang/SensorSim-multistream")
from ts_ssl.eval.multistream_datasets import build_multistream_loaders

MODE = os.environ.get("MODE", "real_only")
SIM_RATIO = float(os.environ.get("SIM_RATIO", "2.0"))
OUT = os.environ.get("OUT", "/work/hdd/bgbj/miralemzhang/multistream-scratch/smoke_batch.npz")

cfg = {
    "multistream": {
        "window_sec": 10,
        "sampling_rate": 20,
        "channels": 3,
        "dataset": {
            "name": "Opp_g",
            "real_root": "/projects/besp/miralemzhang/UniMTS_orig_eval/UniMTS_data",
            "sim_root": "/projects/besp/miralemzhang/UniMTS_22lk/ppdaplus_22lk_v2",
            "mode": MODE,
            "sim_ratio": SIM_RATIO if MODE == "real_plus_sim" else 0.0,
            "val_frac": 0.1,
            "batch_size": 32,
            "num_workers": 2,
            "seed": 0,
            "accel_unit": "g",
            "sim_max_train": None,
            "return_domain": MODE == "real_plus_sim",
        },
    }
}

b = build_multistream_loaders(cfg)
xb = next(iter(b["train"]))
x = xb[0].detach().cpu().numpy().astype("float32")
y = xb[1].detach().cpu().numpy().astype("int64")
dom_msg = ""
if len(xb) > 2:  # (x, y, d) domain tags for real_plus_sim
    d = xb[2].detach().cpu().numpy().astype("int64")
    dom_msg = f" | domain(real=0,sim=1): real={int((d == 0).sum())} sim={int((d == 1).sum())}"
np.savez(
    OUT,
    x=x, y=y,
    stream_names=np.array([str(s) for s in b["stream_names"]]),
    num_classes=np.int64(b["num_classes"]),
)
print(f"[dump] MODE={MODE} -> {OUT}", flush=True)
print(f"[dump] x={x.shape} y={y.shape} K={len(b['stream_names'])} "
      f"classes={b['num_classes']} streams={list(b['stream_names'])}", flush=True)
print(f"[dump] x range [{x.min():.3f},{x.max():.3f}] label set={sorted(set(y.tolist()))}{dom_msg}", flush=True)
