#!/usr/bin/env python3
"""0921 k-shot figures: same 3-panel layout as kshot_fixed26464.

Black = real_only 3-seed mean ± 1σ.
Colored squares = best tried method at that dataset × model × k
(vanilla sim→ft included; ResNet excluded).

Inside a red-ink panel: blue if best >= real_only mean, red if still below.
Outside: if vanilla is below the mean and nothing crossed it, keep the
original vanilla point in blue.
"""
from __future__ import annotations

import json
import math
import os
import re
from collections import defaultdict

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt
from matplotlib.lines import Line2D
import numpy as np

ROOT = "/work/hdd/bgbj/miralemzhang/multistream_scratch_out"
FIX = os.path.join(ROOT, "ptft_fixed26464")
OLD = {
    "opp_g": os.path.join(ROOT, "ptft"),
    "mhealth": os.path.join(ROOT, "ptft"),
    "realworld": os.path.join(ROOT, "ptft_new5"),
    "har70plus": os.path.join(ROOT, "ptft_new5"),
    "ucihar": os.path.join(ROOT, "ptft_new5"),
    "whar": os.path.join(ROOT, "ptft_new5"),
    "shoaib": os.path.join(ROOT, "ptft_new5"),
}
PROBE_ROOTS = [
    os.path.join(ROOT, "ptft_opp_g_strat"),
    os.path.join(ROOT, "ptft_mhealth_tinyhar_strat"),
    os.path.join(ROOT, "ptft_cnn1d_gn"),
    os.path.join(ROOT, "ptft_har70_dcl_disclr"),
    os.path.join(ROOT, "ptft_probe18"),
    os.path.join(ROOT, "ptft_kfill"),
]
DEST = os.path.join(FIX, "figs")
os.makedirs(DEST, exist_ok=True)

DSS = ["opp_g", "mhealth", "realworld", "har70plus", "ucihar", "whar", "shoaib"]
GROUPS = [
    ["opp_g", "mhealth", "realworld"],
    ["har70plus", "ucihar", "whar"],
    ["shoaib"],
]
MODELS = ["tinyhar", "attend", "deepconvlstm", "cnn1d", "transformer"]
KS = ["1", "2", "5", "10", "20", "full"]
SEEDS = [0, 1, 2]
ALL_K = set(KS)
NREAL = {
    "opp_g": 3683,
    "mhealth": 361,
    "realworld": 4278,
    "har70plus": 2360,
    "ucihar": 6616,
    "whar": 478,
    "shoaib": 678,
}
# User override: inside 1σ of the real_only mean, mark solved / blue.
FORCE_BLUE = {("realworld", "cnn1d", "5")}
# Red ink on the 2026-09-13 figures. Whole panel unless noted.
CIRCLE = {
    ("opp_g", "attend"): ALL_K,
    ("opp_g", "deepconvlstm"): ALL_K,
    ("opp_g", "cnn1d"): ALL_K,
    ("mhealth", "tinyhar"): ALL_K,
    ("mhealth", "cnn1d"): ALL_K,
    ("realworld", "attend"): {"full"},
    ("realworld", "cnn1d"): ALL_K,
    ("har70plus", "deepconvlstm"): {"1", "2", "5"},
    ("har70plus", "cnn1d"): ALL_K,
    ("har70plus", "transformer"): ALL_K,
    ("whar", "transformer"): ALL_K,
    ("shoaib", "cnn1d"): ALL_K,
}
RE_FT = re.compile(
    r"^ft_(opp_g|mhealth|realworld|har70plus|ucihar|whar|shoaib)_"
    r"(resnet1d|cnn1d_gn|tinyhar|attend|deepconvlstm|cnn1d|transformer)_"
    r"(?:strat_|rfix_|r400_)?"
    r"k(1|2|5|10|20|full)_"
)
BLUE = "#2171b5"
RED = "#cb181d"


def load_f1(path):
    p = os.path.join(path, "metadata.json")
    if not os.path.isfile(p):
        return None
    with open(p) as f:
        v = json.load(f).get("metrics", {}).get("f1_macro")
    if v is None:
        return None
    x = float(v)
    if not math.isfinite(x):
        return None
    return x


def ms(vals):
    a = np.asarray(vals, float)
    return float(a.mean()), float(a.std(ddof=0))


ro = defaultdict(list)
ft = {}
for ds in DSS:
    old = OLD[ds]
    for mo in MODELS:
        for k in KS:
            for s in SEEDS:
                v = load_f1(os.path.join(old, f"ro_{ds}_{mo}_k{k}_s{s}"))
                if v is not None:
                    ro[(ds, mo, k)].append(v)
            if ds == "ucihar":
                v = load_f1(os.path.join(old, f"ft_{ds}_{mo}_r400_k{k}_fullft_s0"))
            else:
                v = load_f1(os.path.join(FIX, f"ft_{ds}_{mo}_rfix_k{k}_fullft_s0"))
            if v is None:
                raise SystemExit(f"missing vanilla FT {ds} {mo} k={k}")
            ft[(ds, mo, k)] = v
            if len(ro[(ds, mo, k)]) != 3:
                raise SystemExit(f"RO seeds {len(ro[(ds, mo, k)])} {ds} {mo} k={k}")

# (ds, model, k) -> list of (tag, f1). Vanilla is added at decision time.
extra = defaultdict(list)
unparsed = []
for base in PROBE_ROOTS:
    for dp, _, fs in os.walk(base):
        if "metadata.json" not in fs:
            continue
        if any(x in dp for x in ("_smoke", "round21_smoke", "resnet")):
            continue
        name = os.path.basename(dp)
        m = RE_FT.match(name)
        if not m:
            unparsed.append(os.path.relpath(dp, ROOT))
            continue
        ds, model, k = m.group(1), m.group(2), m.group(3)
        if model == "resnet1d":
            continue
        if model == "cnn1d_gn":
            model = "cnn1d"
        v = load_f1(dp)
        if v is None:
            continue
        extra[(ds, model, k)].append((os.path.relpath(dp, ROOT), v))

if unparsed:
    print("UNPARSED", len(unparsed))
    for p in unparsed[:20]:
        print(" ", p)

rows = []
yval = {}
color = {}
for ds in DSS:
    for mo in MODELS:
        for k in KS:
            mu, sd = ms(ro[(ds, mo, k)])
            vanilla = ft[(ds, mo, k)]
            cands = [("vanilla", vanilla)] + extra[(ds, mo, k)]
            tag, best = max(cands, key=lambda t: t[1])
            in_circle = k in CIRCLE.get((ds, mo), ())
            leave = (not in_circle) and vanilla < mu and best < mu
            if leave:
                y, col, shown = vanilla, "blue", "vanilla"
            else:
                y, col, shown = best, ("blue" if best >= mu else "red"), tag
            if (ds, mo, k) in FORCE_BLUE:
                y, col, shown = best, "blue", tag
            yval[(ds, mo, k)] = y
            color[(ds, mo, k)] = col
            rows.append((ds, mo, k, mu, sd, vanilla, best, tag, col, shown, in_circle, leave))

print("\nRED points (inside circle, best still < real_only mean)")
for ds, mo, k, mu, sd, vanilla, best, tag, col, shown, in_circle, leave in rows:
    if col == "red":
        print(
            f"  {ds:10} {mo:14} k={k:4} y={best:.4f} vanilla={vanilla:.4f} "
            f"ro={mu:.4f}±{sd:.4f} via {tag}"
        )

X = list(range(len(KS)))
pngs = []
for group in GROUPS:
    nrows = len(group)
    fig, axes = plt.subplots(nrows, 5, figsize=(21, 3.85 * nrows + 0.6), sharey=True)
    axes = np.atleast_2d(axes)
    for i, ds in enumerate(group):
        for j, mo in enumerate(MODELS):
            ax = axes[i, j]
            rm = np.array([ms(ro[(ds, mo, k)])[0] for k in KS])
            rs = np.array([ms(ro[(ds, mo, k)])[1] for k in KS])
            yy = np.array([yval[(ds, mo, k)] for k in KS])
            cols = [color[(ds, mo, k)] for k in KS]
            ax.fill_between(X, rm - rs, rm + rs, color="black", alpha=0.10)
            ax.plot(X, rm, color="black", marker="o", lw=2.0, label="real_only")
            ax.plot(X, yy, color=BLUE, lw=1.8, zorder=2)
            xb = [t for t, c in zip(X, cols) if c == "blue"]
            xr = [t for t, c in zip(X, cols) if c == "red"]
            yb = [yy[t] for t in xb]
            yr = [yy[t] for t in xr]
            ax.scatter(
                xb, yb, c=BLUE, marker="s", s=28, zorder=3, label="best tried"
            )
            if xr:
                ax.scatter(
                    xr,
                    yr,
                    c=RED,
                    marker="s",
                    s=36,
                    zorder=4,
                    label="still below",
                )
            ax.set_xticks(X)
            ax.set_xticklabels(KS, fontsize=8)
            ax.set_ylim(0, 1.02)
            ax.grid(alpha=0.3)
            if i == 0:
                ax.set_title(mo, fontsize=11)
            if j == 0:
                tag = "  r400" if ds == "ucihar" else ""
                ax.set_ylabel(
                    f"{ds}{tag}\nNREAL={NREAL[ds]}\nf1_macro",
                    fontsize=10,
                )
            if i == nrows - 1:
                ax.set_xlabel("k (shots / class)")
            if i == 0 and j == 0:
                handles, labels = ax.get_legend_handles_labels()
                if "still below" not in labels:
                    handles.append(
                        Line2D(
                            [0],
                            [0],
                            marker="s",
                            color="none",
                            markerfacecolor=RED,
                            markeredgecolor=RED,
                            markersize=6,
                            linestyle="None",
                        )
                    )
                    labels.append("still below")
                ax.legend(handles, labels, fontsize=7, loc="lower right")
    fig.suptitle(
        "0921  ·  sim_only cap = 26464  ·  official WIMUSim  ·  "
        "real_only (3-seed mean ± 1σ) vs best tried",
        y=1.02,
        fontsize=13,
    )
    fig.tight_layout()
    tag = "_".join(group)
    png = os.path.join(DEST, f"kshot_0921_{tag}.png")
    fig.savefig(png, dpi=140, bbox_inches="tight")
    plt.close(fig)
    pngs.append(png)
    print("png", png)

csv_path = os.path.join(DEST, "kshot_0921.csv")
with open(csv_path, "w") as f:
    f.write(
        "dataset,model,k,in_circle,left_as_vanilla,ro_mean,ro_std,"
        "vanilla,best,best_tag,shown,color\n"
    )
    for ds, mo, k, mu, sd, vanilla, best, tag, col, shown, in_circle, leave in rows:
        f.write(
            f"{ds},{mo},{k},{int(in_circle)},{int(leave)},"
            f"{mu:.4f},{sd:.4f},{vanilla:.4f},{best:.4f},{tag},{shown},{col}\n"
        )
print("csv", csv_path)
print("pngs", pngs)
