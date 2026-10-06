#!/usr/bin/env python3
"""Overlay cnn1d GroupNorm (official + paper-only) on the BN 26464 k-shot curves."""
from __future__ import annotations

import csv
import json
import os

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt
import numpy as np

GN = "/work/hdd/bgbj/miralemzhang/multistream_scratch_out/ptft_cnn1d_gn"
CSV = "/work/hdd/bgbj/miralemzhang/multistream_scratch_out/ptft_fixed26464/figs/kshot_fixed26464.csv"
DEST = os.path.join(GN, "figs")
os.makedirs(DEST, exist_ok=True)

KS = ["1", "2", "5", "10", "20", "full"]
DS = ["mhealth", "shoaib", "realworld"]
X = list(range(len(KS)))
YMIN = {"mhealth": 0.45, "shoaib": 0.45, "realworld": 0.20}


def load_f1(path):
    with open(os.path.join(path, "metadata.json")) as f:
        return float(json.load(f)["metrics"]["f1_macro"])


bn = {}
ro = {}
ro_std = {}
with open(CSV) as f:
    for r in csv.DictReader(f):
        if r["model"] != "cnn1d" or r["dataset"] not in DS:
            continue
        key = (r["dataset"], r["k"])
        bn[key] = float(r["ft"])
        ro[key] = float(r["ro_mean"])
        ro_std[key] = float(r["ro_std"])


def gn_ready(ds: str) -> bool:
    for eng in ("official", "paper"):
        for k in KS:
            p = os.path.join(GN, eng, f"ft_{ds}_cnn1d_gn_rfix_k{k}_fullft_s0", "metadata.json")
            if not os.path.isfile(p):
                return False
    return True


def draw(ax, ds: str, *, ylabel: bool, legend: bool) -> None:
    rm = np.array([ro[(ds, k)] for k in KS])
    rs = np.array([ro_std[(ds, k)] for k in KS])
    bn_y = np.array([bn[(ds, k)] for k in KS])
    off = np.array(
        [load_f1(os.path.join(GN, "official", f"ft_{ds}_cnn1d_gn_rfix_k{k}_fullft_s0")) for k in KS]
    )
    pap = np.array(
        [load_f1(os.path.join(GN, "paper", f"ft_{ds}_cnn1d_gn_rfix_k{k}_fullft_s0")) for k in KS]
    )
    ax.fill_between(X, rm - rs, rm + rs, color="black", alpha=0.10)
    ax.plot(X, rm, color="black", marker="o", lw=2.0, label="real_only (3-seed)")
    ax.plot(X, bn_y, color="#2171b5", marker="s", lw=1.7, label="BN sim→ft official")
    ax.plot(X, off, color="#238b45", marker="D", lw=1.8, label="GN sim→ft official")
    ax.plot(X, pap, color="#e6550d", marker="^", lw=1.6, ls="--", label="GN sim→ft paper-only")
    ax.set_xticks(X)
    ax.set_xticklabels(KS)
    ax.set_ylim(YMIN[ds], 1.02)
    ax.grid(alpha=0.3)
    ax.set_title(ds, fontsize=12)
    ax.set_xlabel("k (shots / class)")
    if ylabel:
        ax.set_ylabel("f1_macro")
    if legend:
        ax.legend(fontsize=7.5, loc="best")


ready = [ds for ds in DS if gn_ready(ds)]
if not ready:
    raise SystemExit("no complete GN datasets yet")

fig, axes = plt.subplots(1, len(ready), figsize=(5.8 * len(ready), 4.4), sharey=False)
if len(ready) == 1:
    axes = [axes]
for i, ds in enumerate(ready):
    draw(axes[i], ds, ylabel=(i == 0), legend=(i == 0))
fig.suptitle(
    "cnn1d  ·  GroupNorm(8) vs BatchNorm  ·  cap=26464  ·  seed 0 full-ft",
    y=1.03,
    fontsize=13,
)
fig.tight_layout()
png = os.path.join(DEST, "cnn1d_gn_" + "_".join(ready) + ".png")
fig.savefig(png, dpi=150, bbox_inches="tight")
plt.close(fig)
print("png", png)

if gn_ready("realworld"):
    fig, ax = plt.subplots(figsize=(6.2, 4.4))
    draw(ax, "realworld", ylabel=True, legend=True)
    ax.set_title("realworld  ·  cnn1d")
    fig.suptitle(
        "cnn1d GroupNorm(8)  ·  cap=26464  ·  4 curves",
        y=1.03,
        fontsize=12,
    )
    fig.tight_layout()
    png_rw = os.path.join(DEST, "cnn1d_gn_realworld.png")
    fig.savefig(png_rw, dpi=150, bbox_inches="tight")
    plt.close(fig)
    print("png", png_rw)
