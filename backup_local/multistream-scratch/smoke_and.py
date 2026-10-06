"""Smoke: feed OUR real multi-stream batch through Attend-and-Discriminate.
A&D FeatureExtractor expects [B, T, C]; internally unsqueezes to [B,1,T,C].
Design A: per-stream (C=3). Design C: early fusion (C=K*3).
"""
import sys
import numpy as np
import torch

REPO = "/work/hdd/bgbj/miralemzhang/multistream-scratch/Attend-And-Discriminate"
sys.path.insert(0, REPO)
from models import AttendDiscriminate

import os
dev = "cuda" if torch.cuda.is_available() else "cpu"
NPZ = os.environ.get("NPZ", "/work/hdd/bgbj/miralemzhang/multistream-scratch/smoke_batch.npz")
d = np.load(NPZ, allow_pickle=True)
x = torch.from_numpy(d["x"]).to(dev)          # [B, K, 3, T]
num_classes = int(d["num_classes"])
B, K, C, T = x.shape
print(f"[a&d] batch x={tuple(x.shape)} num_classes={num_classes} dev={dev}", flush=True)


def make(input_dim):
    cfg = dict(
        model="AttendDiscriminate", dataset="smoke", input_dim=input_dim,
        hidden_dim=128, filter_num=64, filter_size=5, enc_num_layers=2,
        enc_is_bidirectional=False, dropout=0.5, dropout_rnn=0.25, dropout_cls=0.5,
        activation="ReLU", sa_div=1, num_class=num_classes,
        train_mode=False, experiment="test_models",
    )
    return AttendDiscriminate(**cfg).to(dev)


# Design A: per-stream, input [B, T, C=3]
xa = x[:, 0].permute(0, 2, 1).contiguous()  # [B,T,3]
mA = make(C)
zA, logitsA = mA(xa)
print(f"[a&d][A per-stream] in={tuple(xa.shape)} -> feat={tuple(zA.shape)} logits={tuple(logitsA.shape)}  OK", flush=True)

# Design C: early fusion, input [B, T, K*3]
xc = x.reshape(B, K * C, T).permute(0, 2, 1).contiguous()  # [B,T,K*3]
mC = make(K * C)
zC, logitsC = mC(xc)
print(f"[a&d][C early-fusion] in={tuple(xc.shape)} -> feat={tuple(zC.shape)} logits={tuple(logitsC.shape)}  OK", flush=True)
print("[a&d] PASS", flush=True)
