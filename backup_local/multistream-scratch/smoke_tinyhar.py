"""Smoke: feed OUR real multi-stream batch through TinyHAR.
Design A (per-stream encoder): input per stream [B,3,200] -> TinyHAR wants [B,1,T,C].
Design C (early fusion): all K streams concatenated on channel axis -> C=K*3.
"""
import sys
import numpy as np
import torch

REPO = "/work/hdd/bgbj/miralemzhang/multistream-scratch/ISWC22-HAR"
sys.path.insert(0, REPO)
from models.TinyHAR import TinyHAR_Model

import os
dev = "cuda" if torch.cuda.is_available() else "cpu"
NPZ = os.environ.get("NPZ", "/work/hdd/bgbj/miralemzhang/multistream-scratch/smoke_batch.npz")
d = np.load(NPZ, allow_pickle=True)
x = torch.from_numpy(d["x"]).to(dev)          # [B, K, 3, T]
num_classes = int(d["num_classes"])
B, K, C, T = x.shape
print(f"[tinyhar] batch x={tuple(x.shape)} num_classes={num_classes} dev={dev}", flush=True)

# Authors' recommended block combination (whar-models default):
#   cross-channel interaction=attn, aggregation=FC, temporal=gru, temporal-agg=FC.
# (The library's bare default "filter" aggregation has a dim bug for K=3.)
COMBO = dict(
    filter_num=64,
    cross_channel_interaction_type="attn",
    cross_channel_aggregation_type="FC",
    temporal_info_interaction_type="gru",
    temporal_info_aggregation_type="FC",
)

# --- Design A: per-stream TinyHAR encoder, forward each stream ---
# TinyHAR forward expects [B, 1, T, C_sensor]; per-stream C_sensor=3.
xa = x[:, 0].permute(0, 2, 1).unsqueeze(1).contiguous()  # [B,1,T,3]
mA = TinyHAR_Model(input_shape=(B, 1, T, C), number_class=num_classes, **COMBO).to(dev)
yA = mA(xa)
print(f"[tinyhar][A per-stream] in={tuple(xa.shape)} -> logits={tuple(yA.shape)}  OK", flush=True)

# --- Design C: early fusion, all K streams as C=K*3 sensor channels ---
xc = x.reshape(B, K * C, T).permute(0, 2, 1).unsqueeze(1).contiguous()  # [B,1,T,K*3]
mC = TinyHAR_Model(input_shape=(B, 1, T, K * C), number_class=num_classes, **COMBO).to(dev)
yC = mC(xc)
print(f"[tinyhar][C early-fusion] in={tuple(xc.shape)} -> logits={tuple(yC.shape)}  OK", flush=True)
print("[tinyhar] PASS", flush=True)
