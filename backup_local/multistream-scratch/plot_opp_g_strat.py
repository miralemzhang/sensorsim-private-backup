#!/usr/bin/env python3
"""opp_g k-shot: real_only vs random 26464 vs class-quota (official + paper).

Same line style as plot_cnn1d_gn.py / plot_opp_g_attend_strat.py.
Writes one 5-panel grid plus a per-model PNG.
"""
from __future__ import annotations

import json
import os

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt
import numpy as np

KS = ["1", "2", "5", "10", "20", "full"]
X = list(range(len(KS)))
MODELS = ["attend", "tinyhar", "deepconvlstm", "cnn1d", "transformer"]
RO = "/work/hdd/bgbj/miralemzhang/multistream_scratch_out/ptft"
RAND = "/work/hdd/bgbj/miralemzhang/multistream_scratch_out/ptft_fixed26464"
STRAT = "/work/hdd/bgbj/miralemzhang/multistream_scratch_out/ptft_opp_g_strat"
DEST = os.path.join(STRAT, "figs")
os.makedirs(DEST, exist_ok=True)


def load_f1(path: str) -> float:
    with open(os.path.join(path, "metadata.json")) as f:
        return float(json.load(f)["metrics"]["f1_macro"])


def curves(model: str):
    rm, rs, rand, off, pap = [], [], [], [], []
    for k in KS:
        vals = [load_f1(os.path.join(RO, f"ro_opp_g_{model}_k{k}_s{s}")) for s in (0, 1, 2)]
        a = np.asarray(vals, float)
        rm.append(float(a.mean()))
        rs.append(float(a.std(ddof=0)))
        rand.append(load_f1(os.path.join(RAND, f"ft_opp_g_{model}_rfix_k{k}_fullft_s0")))
        off.append(load_f1(os.path.join(STRAT, "official", f"ft_opp_g_{model}_strat_k{k}_fullft_s0")))
        pap.append(load_f1(os.path.join(STRAT, "paper", f"ft_opp_g_{model}_strat_k{k}_fullft_s0")))
    return np.array(rm), np.array(rs), np.array(rand), np.array(off), np.array(pap)


def draw(ax, model: str, *, ylabel: bool, legend: bool) -> None:
    rm, rs, rand, off, pap = curves(model)
    ax.fill_between(X, rm - rs, rm + rs, color="black", alpha=0.10)
    ax.plot(X, rm, color="black", marker="o", lw=2.0, label="real_only (3-seed)")
    ax.plot(X, rand, color="#2171b5", marker="s", lw=1.7, label="random sim→ft official")
    ax.plot(X, off, color="#238b45", marker="D", lw=1.8, label="strat sim→ft official")
    ax.plot(X, pap, color="#e6550d", marker="^", lw=1.6, ls="--", label="strat sim→ft paper-only")
    ax.set_xticks(X)
    ax.set_xticklabels(KS)
    ax.set_ylim(0.25 if model != "attend" else 0.45, 1.02)
    ax.grid(alpha=0.3)
    ax.set_title(f"opp_g  ·  {model}", fontsize=12)
    ax.set_xlabel("k (shots / class)")
    if ylabel:
        ax.set_ylabel("f1_macro")
    if legend:
        ax.legend(fontsize=7.5, loc="best")


fig, axes = plt.subplots(1, 5, figsize=(5.8 * 5, 4.4), sharey=True)
for i, model in enumerate(MODELS):
    draw(axes[i], model, ylabel=(i == 0), legend=(i == 0))
fig.suptitle(
    "opp_g  ·  class-quota 26464 vs random.sample  ·  cap=26464  ·  seed 0 full-ft",
    y=1.03,
    fontsize=13,
)
fig.tight_layout()
grid = os.path.join(DEST, "opp_g_strat.png")
fig.savefig(grid, dpi=150, bbox_inches="tight")
plt.close(fig)
print("png", grid)

for model in MODELS:
    fig, ax = plt.subplots(figsize=(6.2, 4.4))
    draw(ax, model, ylabel=True, legend=True)
    fig.suptitle(
        f"{model}  ·  class-quota 26464 vs random.sample  ·  cap=26464  ·  seed 0 full-ft",
        y=1.03,
        fontsize=12,
    )
    fig.tight_layout()
    png = os.path.join(DEST, f"opp_g_{model}_strat.png")
    fig.savefig(png, dpi=150, bbox_inches="tight")
    plt.close(fig)
    print("png", png)
