#!/usr/bin/env python3
"""Official source-code: real_only vs unified sim_only cap=26464 k-shot full-ft.

Six HARs were re-pretrained at 26464; ucihar reuses official r400 (already 26464).
real_only is the existing 3-seed official baseline. Blue line is seed=0 full-ft.
"""
from __future__ import annotations

import json
import math
import os
from collections import defaultdict

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt
import numpy as np

FIX = "/work/hdd/bgbj/miralemzhang/multistream_scratch_out/ptft_fixed26464"
OLD = {
    "opp_g": "/work/hdd/bgbj/miralemzhang/multistream_scratch_out/ptft",
    "mhealth": "/work/hdd/bgbj/miralemzhang/multistream_scratch_out/ptft",
    "realworld": "/work/hdd/bgbj/miralemzhang/multistream_scratch_out/ptft_new5",
    "har70plus": "/work/hdd/bgbj/miralemzhang/multistream_scratch_out/ptft_new5",
    "ucihar": "/work/hdd/bgbj/miralemzhang/multistream_scratch_out/ptft_new5",
    "whar": "/work/hdd/bgbj/miralemzhang/multistream_scratch_out/ptft_new5",
    "shoaib": "/work/hdd/bgbj/miralemzhang/multistream_scratch_out/ptft_new5",
}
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
MET = "f1_macro"
NREAL = {
    "opp_g": 3683,
    "mhealth": 361,
    "realworld": 4278,
    "har70plus": 2360,
    "ucihar": 6616,
    "whar": 478,
    "shoaib": 678,
}
CAP = 26464


def load_f1(path):
    p = os.path.join(path, "metadata.json")
    if not os.path.isfile(p):
        return None
    with open(p) as f:
        v = json.load(f).get("metrics", {}).get(MET)
    if v is None or (isinstance(v, float) and math.isnan(v)):
        return None
    return float(v)


def r4(x):
    if x is None or (isinstance(x, float) and (math.isnan(x) or math.isinf(x))):
        return None
    return round(float(x), 4)


def ms(vals):
    a = np.asarray(vals, float)
    if len(a) == 0:
        return (float("nan"), float("nan"), 0)
    return float(a.mean()), float(a.std(ddof=0)), len(a)


ro = defaultdict(list)  # (ds, mo, k) -> [f1]
ft = {}  # (ds, mo, k) -> f1
src = {}  # (ds, mo) -> "rfix" | "official_r400"

print("loading…", flush=True)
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
                src[(ds, mo)] = "official_r400"
            else:
                v = load_f1(os.path.join(FIX, f"ft_{ds}_{mo}_rfix_k{k}_fullft_s0"))
                src[(ds, mo)] = "rfix"
            if v is None:
                raise SystemExit(f"missing FT {ds} {mo} k={k}")
            ft[(ds, mo, k)] = v

# completeness
for ds in DSS:
    for mo in MODELS:
        for k in KS:
            if len(ro[(ds, mo, k)]) != 3:
                raise SystemExit(f"RO seeds {len(ro[(ds, mo, k)])} {ds} {mo} k={k}")

X = list(range(len(KS)))
payload = {"ks": KS, "cap": CAP, "nreal": NREAL, "groups": []}
pngs = []

for group in GROUPS:
    nrows = len(group)
    fig, axes = plt.subplots(nrows, 5, figsize=(21, 3.85 * nrows + 0.6), sharey=True)
    axes = np.atleast_2d(axes)
    group_rows = []
    for i, ds in enumerate(group):
        row_models = []
        for j, mo in enumerate(MODELS):
            ax = axes[i, j]
            rm = np.array([ms(ro[(ds, mo, k)])[0] for k in KS])
            rs = np.array([ms(ro[(ds, mo, k)])[1] for k in KS])
            ax.fill_between(X, rm - rs, rm + rs, color="black", alpha=0.10)
            ax.plot(X, rm, color="black", marker="o", lw=2.0, label="real_only")
            fm = np.array([ft[(ds, mo, k)] for k in KS])
            ax.plot(
                X, fm, color="#2171b5", marker="s", lw=1.8, label="sim→ft 26464"
            )
            ax.set_xticks(X)
            ax.set_xticklabels(KS, fontsize=8)
            ax.set_ylim(0, 1.02)
            ax.grid(alpha=0.3)
            if i == 0:
                ax.set_title(mo, fontsize=11)
            if j == 0:
                tag = "  r400" if src[(ds, mo)] == "official_r400" else ""
                ax.set_ylabel(
                    f"{ds}{tag}\nNREAL={NREAL[ds]}\nf1_macro",
                    fontsize=10,
                )
            if i == nrows - 1:
                ax.set_xlabel("k (shots / class)")
            if i == 0 and j == 0:
                ax.legend(fontsize=7, loc="lower right")
            lifts = [r4(ft[(ds, mo, k)] - ms(ro[(ds, mo, k)])[0]) for k in KS]
            row_models.append(
                {
                    "mo": mo,
                    "ro": [r4(ms(ro[(ds, mo, k)])[0]) for k in KS],
                    "ro_std": [r4(ms(ro[(ds, mo, k)])[1]) for k in KS],
                    "ft": [r4(ft[(ds, mo, k)]) for k in KS],
                    "lift": lifts,
                    "src": src[(ds, mo)],
                }
            )
        group_rows.append({"ds": ds, "nreal": NREAL[ds], "models": row_models})
    fig.suptitle(
        f"sim_only cap = {CAP}  ·  official WIMUSim  ·  real_only (3-seed mean ± 1σ) vs sim→ft (seed 0)",
        y=1.02,
        fontsize=13,
    )
    fig.tight_layout()
    tag = "_".join(group)
    png = os.path.join(DEST, f"kshot_fixed26464_{tag}.png")
    fig.savefig(png, dpi=140, bbox_inches="tight")
    plt.close(fig)
    pngs.append(png)
    payload["groups"].append({"datasets": group, "rows": group_rows, "png": png})
    print("png", png)

# k=1 lift table
print(f"\n=== k=1 f1  real_only vs sim26464 ===")
print(f"{'ds':10s} {'model':14s} {'RO':6s} {'sim':6s} {'lift':7s} {'src':14s}")
k1 = []
for ds in DSS:
    for mo in MODELS:
        rov = ms(ro[(ds, mo, "1")])[0]
        fv = ft[(ds, mo, "1")]
        lift = fv - rov
        print(f"{ds:10s} {mo:14s} {rov:6.3f} {fv:6.3f} {lift:+7.3f} {src[(ds, mo)]}")
        k1.append(
            {
                "ds": ds,
                "mo": mo,
                "ro": r4(rov),
                "ft": r4(fv),
                "lift": r4(lift),
                "src": src[(ds, mo)],
            }
        )
payload["k1"] = k1

# per-dataset mean k=1 lift over 5 models
print("\n=== k=1 lift mean over 5 models ===")
ds_lift = {}
for ds in DSS:
    lifts = [ft[(ds, mo, "1")] - ms(ro[(ds, mo, "1")])[0] for mo in MODELS]
    mu = float(np.mean(lifts))
    ds_lift[ds] = r4(mu)
    print(f"  {ds:10s}  {mu:+.3f}   NREAL={NREAL[ds]}  cap/NREAL={CAP/NREAL[ds]:.1f}x")
payload["k1_ds_mean"] = ds_lift

# k=1 lift grouped bars (5 models × 7 HAR)
fig, ax = plt.subplots(figsize=(12.4, 4.4))
x = np.arange(len(DSS))
w = 0.15
for j, mo in enumerate(MODELS):
    lifts = [ft[(ds, mo, "1")] - ms(ro[(ds, mo, "1")])[0] for ds in DSS]
    ax.bar(x + (j - 2) * w, lifts, w, label=mo)
ax.axhline(0.0, color="black", lw=0.8)
ax.set_xticks(x)
ax.set_xticklabels(DSS)
ax.set_ylabel("Δ f1_macro at k=1")
ax.set_xlabel("dataset")
ax.set_title(
    "k=1 lift  ·  sim→ft 26464 (seed 0) − real_only (3-seed mean)",
    fontsize=12,
)
ax.legend(ncols=5, fontsize=8, loc="upper left")
ax.grid(axis="y", alpha=0.3)
fig.tight_layout()
k1_png = os.path.join(DEST, "kshot_fixed26464_k1_lift.png")
fig.savefig(k1_png, dpi=140, bbox_inches="tight")
plt.close(fig)
pngs.append(k1_png)
payload["k1_png"] = k1_png
print("png", k1_png)

csv_path = os.path.join(DEST, "kshot_fixed26464.csv")
with open(csv_path, "w") as f:
    f.write("dataset,model,k,nreal,cap,src,ro_mean,ro_std,ft,lift\n")
    for ds in DSS:
        for mo in MODELS:
            for k in KS:
                mu, sd, _ = ms(ro[(ds, mo, k)])
                fv = ft[(ds, mo, k)]
                f.write(
                    f"{ds},{mo},{k},{NREAL[ds]},{CAP},{src[(ds, mo)]},"
                    f"{r4(mu)},{r4(sd)},{r4(fv)},{r4(fv - mu)}\n"
                )
payload["csv"] = csv_path
print("csv", csv_path)

out_json = os.path.join(DEST, "fixed26464_payload.json")
with open(out_json, "w") as f:
    json.dump(payload, f)
print("payload", out_json)
print("pngs", pngs)
