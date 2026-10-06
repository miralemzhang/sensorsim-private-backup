#!/usr/bin/env python3
"""har70plus / shoaib with a ResNet real_only baseline.

har70plus squares: ResNet sim→ft; k=10 is red.
shoaib squares: max(vanilla cnn1d sim→ft, ResNet sim→ft); k=20 is red.
"""
from __future__ import annotations

import json
import math
import os

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt
import numpy as np

ROOT = "/work/hdd/bgbj/miralemzhang/multistream_scratch_out"
RES = os.path.join(ROOT, "ptft_resnet1d", "official")
FIX = os.path.join(ROOT, "ptft_fixed26464")
DEST = os.path.join(FIX, "figs")
os.makedirs(DEST, exist_ok=True)

KS = ["1", "2", "5", "10", "20", "full"]
SEEDS = [0, 1, 2]
BLUE = "#2171b5"
RED = "#cb181d"


def load_f1(path):
    p = os.path.join(path, "metadata.json")
    with open(p) as f:
        v = json.load(f).get("metrics", {}).get("f1_macro")
    x = float(v)
    if not math.isfinite(x):
        raise SystemExit(f"bad f1 {path}")
    return x


def ro_stats(ds):
    mu, sd = [], []
    for k in KS:
        vals = [load_f1(os.path.join(RES, f"ro_{ds}_resnet1d_k{k}_s{s}")) for s in SEEDS]
        a = np.asarray(vals, float)
        mu.append(float(a.mean()))
        sd.append(float(a.std(ddof=0)))
    return np.asarray(mu), np.asarray(sd)


def resnet_ft(ds):
    return np.asarray(
        [load_f1(os.path.join(RES, f"ft_{ds}_resnet1d_rfix_k{k}_fullft_s0")) for k in KS]
    )


fig, axes = plt.subplots(1, 2, figsize=(10.6, 4.15), sharey=True)
X = list(range(len(KS)))

# har70plus: ResNet FT, k=10 red
ax = axes[0]
rm, rs = ro_stats("har70plus")
yy = resnet_ft("har70plus")
ax.fill_between(X, rm - rs, rm + rs, color="black", alpha=0.10)
ax.plot(X, rm, color="black", marker="o", lw=2.0, label="real_only")
ax.plot(X, yy, color=BLUE, lw=1.8, zorder=2)
blue_i = [i for i, k in enumerate(KS) if k != "10"]
ax.scatter([X[i] for i in blue_i], yy[blue_i], c=BLUE, marker="s", s=28, zorder=3, label="sim→ft")
ax.scatter([X[KS.index("10")]], [yy[KS.index("10")]], c=RED, marker="s", s=36, zorder=4)
ax.set_title("har70plus", fontsize=12)
print("har70plus")
for k, y, m, s in zip(KS, yy, rm, rs):
    print(f"  k={k:4} ft={y:.4f} ro={m:.4f}±{s:.4f}")

# shoaib: max(vanilla cnn1d, ResNet FT), all blue
ax = axes[1]
rm, rs = ro_stats("shoaib")
rn = resnet_ft("shoaib")
cn = np.asarray(
    [load_f1(os.path.join(FIX, f"ft_shoaib_cnn1d_rfix_k{k}_fullft_s0")) for k in KS]
)
yy = np.maximum(rn, cn)
src = ["resnet" if r >= c else "cnn1d" for r, c in zip(rn, cn)]
ax.fill_between(X, rm - rs, rm + rs, color="black", alpha=0.10)
ax.plot(X, rm, color="black", marker="o", lw=2.0, label="real_only")
ax.plot(X, yy, color=BLUE, lw=1.8, zorder=2)
blue_i = [i for i, k in enumerate(KS) if k != "20"]
ax.scatter(
    [X[i] for i in blue_i],
    yy[blue_i],
    c=BLUE,
    marker="s",
    s=28,
    zorder=3,
    label="sim→ft",
)
ax.scatter(
    [X[KS.index("20")]],
    [yy[KS.index("20")]],
    c=RED,
    marker="s",
    s=36,
    zorder=4,
)
ax.set_title("shoaib", fontsize=12)
print("shoaib")
for k, y, c, r, m, s, tag in zip(KS, yy, cn, rn, rm, rs, src):
    print(f"  k={k:4} y={y:.4f} cnn1d={c:.4f} resnet={r:.4f} ro={m:.4f}±{s:.4f} via {tag}")

for ax in axes:
    ax.set_xticks(X)
    ax.set_xticklabels(KS, fontsize=9)
    ax.set_ylim(0, 1.02)
    ax.set_xlabel("k (shots / class)")
    ax.grid(alpha=0.3)
axes[0].set_ylabel("f1_macro")
axes[0].legend(fontsize=8, loc="lower right")
axes[1].legend(fontsize=8, loc="lower right")
fig.suptitle(
    "real_only (3-seed mean ± 1σ) vs sim→ft",
    y=1.03,
    fontsize=12,
)
fig.tight_layout()
png = os.path.join(DEST, "kshot_resnet_har70_shoaib.png")
fig.savefig(png, dpi=140, bbox_inches="tight")
plt.close(fig)
print("png", png)
