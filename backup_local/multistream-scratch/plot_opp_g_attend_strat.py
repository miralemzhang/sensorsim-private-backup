#!/usr/bin/env python3
"""opp_g × attend k-shot, same PNG style as plot_cnn1d_gn.py."""
from __future__ import annotations

import json
import os

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt
import numpy as np

KS = ["1", "2", "5", "10", "20", "full"]
X = list(range(len(KS)))
RO = "/work/hdd/bgbj/miralemzhang/multistream_scratch_out/ptft"
RAND = "/work/hdd/bgbj/miralemzhang/multistream_scratch_out/ptft_fixed26464"
STRAT = "/work/hdd/bgbj/miralemzhang/multistream_scratch_out/ptft_opp_g_strat"
DEST = os.path.join(STRAT, "figs")
os.makedirs(DEST, exist_ok=True)


def load_f1(path: str) -> float:
    with open(os.path.join(path, "metadata.json")) as f:
        return float(json.load(f)["metrics"]["f1_macro"])


rm, rs, rand, off, pap = [], [], [], [], []
for k in KS:
    vals = [load_f1(os.path.join(RO, f"ro_opp_g_attend_k{k}_s{s}")) for s in (0, 1, 2)]
    a = np.asarray(vals, float)
    rm.append(float(a.mean()))
    rs.append(float(a.std(ddof=0)))
    rand.append(load_f1(os.path.join(RAND, f"ft_opp_g_attend_rfix_k{k}_fullft_s0")))
    off.append(load_f1(os.path.join(STRAT, "official", f"ft_opp_g_attend_strat_k{k}_fullft_s0")))
    pap.append(load_f1(os.path.join(STRAT, "paper", f"ft_opp_g_attend_strat_k{k}_fullft_s0")))

rm, rs = np.array(rm), np.array(rs)
rand, off, pap = np.array(rand), np.array(off), np.array(pap)

fig, ax = plt.subplots(figsize=(6.2, 4.4))
ax.fill_between(X, rm - rs, rm + rs, color="black", alpha=0.10)
ax.plot(X, rm, color="black", marker="o", lw=2.0, label="real_only (3-seed)")
ax.plot(X, rand, color="#2171b5", marker="s", lw=1.7, label="random sim→ft official")
ax.plot(X, off, color="#238b45", marker="D", lw=1.8, label="strat sim→ft official")
ax.plot(X, pap, color="#e6550d", marker="^", lw=1.6, ls="--", label="strat sim→ft paper-only")
ax.set_xticks(X)
ax.set_xticklabels(KS)
ax.set_ylim(0.45, 1.02)
ax.grid(alpha=0.3)
ax.set_title("opp_g  ·  attend")
ax.set_xlabel("k (shots / class)")
ax.set_ylabel("f1_macro")
ax.legend(fontsize=7.5, loc="best")
fig.suptitle(
    "attend  ·  class-quota 26464 vs random.sample  ·  cap=26464  ·  seed 0 full-ft",
    y=1.03,
    fontsize=12,
)
fig.tight_layout()
png = os.path.join(DEST, "opp_g_attend_strat.png")
fig.savefig(png, dpi=150, bbox_inches="tight")
plt.close(fig)
print("png", png)
print("RO   ", np.round(rm, 4).tolist())
print("rand ", np.round(rand, 4).tolist())
print("off  ", np.round(off, 4).tolist())
print("paper", np.round(pap, 4).tolist())
