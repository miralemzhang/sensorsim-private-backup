"""Unit smoke for the ts_ssl_scratch package on OUR real batch shape."""
import os
import numpy as np
import torch

from ts_ssl_scratch import EarlyFusionScratchClassifier, build_scratch_encoder
from ts_ssl_scratch.registry import SCRATCH_MODELS

dev = "cuda" if torch.cuda.is_available() else "cpu"
NPZ = os.environ.get("NPZ", "/work/hdd/bgbj/miralemzhang/multistream-scratch/smoke_batch.npz")
d = np.load(NPZ, allow_pickle=True)
x = torch.from_numpy(d["x"]).to(dev)          # [B,K,3,T]
num_classes = int(d["num_classes"])
streams = [str(s) for s in d["stream_names"]]
B, K, C, T = x.shape
Cin = K * C
print(f"[unit] x={tuple(x.shape)} Cin={Cin} classes={num_classes} dev={dev}", flush=True)

for name in SCRATCH_MODELS:
    enc = build_scratch_encoder(name, Cin, T).to(dev)
    z = enc(torch.randn(B, Cin, T, device=dev))
    assert z.ndim == 2 and z.shape[0] == B, f"{name} encoder bad shape {tuple(z.shape)}"
    clf = EarlyFusionScratchClassifier(
        build_scratch_encoder(name, Cin, T).to(dev), streams, num_classes,
        expected_channels=C, expected_samples=T,
    ).to(dev)
    fdim = clf.initialize_head(x[:2])
    logits = clf(x)
    feat = clf.encode_fused(x)
    assert logits.shape == (B, num_classes), f"{name} logits {tuple(logits.shape)}"
    print(f"[unit] {name:12s} enc.out_dim={enc.out_dim:4d} fused_dim={fdim:4d} "
          f"feat={tuple(feat.shape)} logits={tuple(logits.shape)}  OK", flush=True)

print("[unit] ALL OK", flush=True)
