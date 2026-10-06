#!/usr/bin/env python3
"""Aggregate + visualize the sim-pretrain -> real k-shot finetune matrix for the
5 NEW datasets (realworld/ucihar/shoaib + weak whar/har70plus). Same figure style
as the prior opp_g/mhealth run: real_only@k vs sim->ft full-ft (x sim_ratio), with
std bands, real_only@FULL ceiling, and sim_only(best) reference.

For the two weak-test datasets (whar, har70plus) we additionally render accuracy and
f1_weighted (robust to the tiny/absent macro classes) per the agreed caveat.
"""
import os, re, json, math
from collections import defaultdict
import numpy as np
import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt

OUT = "/work/hdd/bgbj/miralemzhang/multistream_scratch_out/ptft_new5"
DEST = "/work/hdd/bgbj/miralemzhang/multistream_scratch_out/ptft_new5_figs"
os.makedirs(DEST, exist_ok=True)

# good-quality first, then the two caveated weak-test sets
DSS = ["ucihar", "realworld", "shoaib", "har70plus", "whar"]
WEAK = {"whar", "har70plus"}     # extra accuracy / f1_weighted panels
MODELS = ["tinyhar", "attend", "deepconvlstm", "cnn1d", "transformer"]
KS = ["1", "2", "5", "10", "20", "full"]
RPS = ["100", "200", "400"]
METRICS = ["f1_macro", "balanced_accuracy", "roc_auc", "accuracy", "f1_weighted"]
DS_RE = "|".join(DSS)
MO_RE = "|".join(MODELS)

RE_FT = re.compile(rf"^ft_({DS_RE})_({MO_RE})_r(\d+)_k(\d+|full)_(fullft|lp)_s(\d+)$")
RE_RO = re.compile(rf"^ro_({DS_RE})_({MO_RE})_k(\d+|full)_s(\d+)$")
RE_PT = re.compile(rf"^pt_({DS_RE})_({MO_RE})_r(\d+)$")

raw = defaultdict(lambda: defaultdict(list))

def load_metrics(d):
    p = os.path.join(OUT, d, "metadata.json")
    if not os.path.isfile(p):
        return None
    with open(p) as f:
        return json.load(f).get("metrics", {})

n_seen = 0
for d in os.listdir(OUT):
    m = load_metrics(d)
    if m is None:
        continue
    if (mt := RE_FT.match(d)):
        ds, mo, rp, k, ftm, s = mt.groups()
        key = ("ft", ds, mo, rp, k, ftm)
    elif (mt := RE_RO.match(d)):
        ds, mo, k, s = mt.groups()
        key = ("ro", ds, mo, k)
    elif (mt := RE_PT.match(d)):
        ds, mo, rp = mt.groups()
        key = ("pt", ds, mo, rp)
    else:
        continue
    for met in METRICS:
        if met in m and m[met] is not None and not (isinstance(m[met], float) and math.isnan(m[met])):
            raw[key][met].append(float(m[met]))
    n_seen += 1

print(f"[agg] parsed {n_seen} job dirs")

def ms(vals):
    a = np.asarray(vals, float)
    return (float(a.mean()), float(a.std(ddof=0)), len(a)) if len(a) else (float("nan"), float("nan"), 0)

# ---- tidy CSV ----
csv_path = os.path.join(DEST, "ptft_new5_agg.csv")
with open(csv_path, "w") as f:
    f.write("kind,dataset,model,sim_ratio,kshot,ft_mode,metric,mean,std,n\n")
    for key, md in sorted(raw.items()):
        kind = key[0]
        if kind == "ft":
            _, ds, mo, rp, k, ftm = key
        elif kind == "ro":
            _, ds, mo, k = key; rp = ""; ftm = ""
        else:
            _, ds, mo, rp = key; k = ""; ftm = ""
        for met in METRICS:
            if md.get(met):
                mu, sd, n = ms(md[met])
                f.write(f"{kind},{ds},{mo},{rp},{k},{ftm},{met},{mu:.5f},{sd:.5f},{n}\n")
print(f"[agg] wrote {csv_path}")

def ro_curve(ds, mo, met):
    return [ms(raw[("ro", ds, mo, k)][met])[:2] if raw[("ro", ds, mo, k)][met] else (np.nan, np.nan) for k in KS]

def ft_curve(ds, mo, rp, ftm, met):
    return [ms(raw[("ft", ds, mo, rp, k, ftm)][met])[:2] if raw[("ft", ds, mo, rp, k, ftm)][met] else (np.nan, np.nan) for k in KS]

def pt_val(ds, mo, rp, met):
    return ms(raw[("pt", ds, mo, rp)][met])[0] if raw[("pt", ds, mo, rp)][met] else np.nan

X = list(range(len(KS)))
BLUES = {"100": "#9ecae1", "200": "#4292c6", "400": "#084594"}

def plot_dataset_metric(ds, met):
    fig, axes = plt.subplots(1, len(MODELS), figsize=(4.2 * len(MODELS), 4.2), sharey=True)
    for ax, mo in zip(axes, MODELS):
        ro = ro_curve(ds, mo, met)
        ro_m = np.array([v[0] for v in ro]); ro_s = np.array([v[1] for v in ro])
        ax.fill_between(X, ro_m - ro_s, ro_m + ro_s, color="black", alpha=0.10, zorder=1)
        ax.plot(X, ro_m, color="black", marker="o", lw=2.4, label="real_only (scratch)", zorder=6)
        for rp in RPS:
            c = ft_curve(ds, mo, rp, "fullft", met)
            m = np.array([v[0] for v in c]); s = np.array([v[1] for v in c])
            ax.fill_between(X, m - s, m + s, color=BLUES[rp], alpha=0.12, zorder=2)
            ax.plot(X, m, color=BLUES[rp], marker="s", lw=2.0, label=f"sim->ft {rp}%")
        ro_full = ro_m[-1]
        ax.axhline(ro_full, color="green", ls="--", lw=1.4, label="real_only (FULL real)")
        pv = np.nanmax([pt_val(ds, mo, rp, met) for rp in RPS])
        ax.axhline(pv, color="gray", ls=":", lw=1.2, label="sim_only (best)")
        ax.set_title(mo); ax.set_xticks(X); ax.set_xticklabels(KS)
        ax.set_xlabel("real shots / class (k)"); ax.grid(alpha=.3)
    axes[0].set_ylabel(met)
    axes[-1].legend(fontsize=8, loc="lower right")
    tag = "  [WEAK TEST: read with caveat]" if ds in WEAK else ""
    fig.suptitle(f"{ds}  —  {met}   (sim-pretrain -> real full-ft k-shot){tag}", y=1.02, fontsize=13)
    fig.tight_layout()
    p = os.path.join(DEST, f"kshot_{ds}_{met}.png")
    fig.savefig(p, dpi=140, bbox_inches="tight"); plt.close(fig)
    return p

paths = []
for ds in DSS:
    mets = ["f1_macro", "balanced_accuracy", "roc_auc"]
    if ds in WEAK:
        mets += ["accuracy", "f1_weighted"]   # robust extras for weak-test sets
    for met in mets:
        paths.append(plot_dataset_metric(ds, met))
print("[agg] figures:")
for p in paths:
    print("  ", p)

# ---- digest: gain of best sim->ft over real_only, per k ----
def digest_metric(metric):
    print(f"\n================ DIGEST: sim->ft(full-ft, best ratio) - real_only  [{metric}] ================")
    for ds in DSS:
        tag = "  (WEAK TEST)" if ds in WEAK else ""
        print(f"\n--- {ds}{tag} ---")
        print("model".ljust(13) + "".join(k.rjust(9) for k in KS))
        for mo in MODELS:
            ro = [v[0] for v in ro_curve(ds, mo, metric)]
            best_ff = []
            for i, k in enumerate(KS):
                cands = [ft_curve(ds, mo, rp, "fullft", metric)[i][0] for rp in RPS]
                best_ff.append(np.nanmax(cands) if not all(np.isnan(cands)) else np.nan)
            deltas = [(bf - r) if not (np.isnan(bf) or np.isnan(r)) else np.nan for bf, r in zip(best_ff, ro)]
            print(mo.ljust(13) + "".join((f"{d:+.3f}" if not np.isnan(d) else "   nan").rjust(9) for d in deltas))

digest_metric("f1_macro")

print("\n================ ABS f1_macro @ k=1 and k=full (real_only | best sim->ft) ================")
for ds in DSS:
    tag = "  (WEAK TEST)" if ds in WEAK else ""
    print(f"\n--- {ds}{tag} ---")
    for mo in MODELS:
        for ki, kl in [(0, "k=1"), (5, "k=full")]:
            ro = ro_curve(ds, mo, "f1_macro")[ki][0]
            bff = np.nanmax([ft_curve(ds, mo, rp, "fullft", "f1_macro")[ki][0] for rp in RPS])
            print(f"  {mo:13s} {kl:7s} real={ro:.3f}  best sim->ft={bff:.3f} (Δ{bff-ro:+.3f})")

print("\n================ DATA-EFFICIENCY: smallest k to MATCH real_only@full (f1_macro) ================")
KNUM = {"1":1,"2":2,"5":5,"10":10,"20":20,"full":9999}
for ds in DSS:
    tag = "  (WEAK TEST)" if ds in WEAK else ""
    print(f"\n--- {ds}{tag} ---")
    for mo in MODELS:
        roc = ro_curve(ds, mo, "f1_macro"); ceil = roc[-1][0]
        def first_reach(getter):
            for i, k in enumerate(KS[:-1]):
                v = getter(i)
                if not np.isnan(v) and v >= ceil - 1e-9:
                    return k
            return "full"
        k_ro = first_reach(lambda i: roc[i][0])
        k_ft = first_reach(lambda i: np.nanmax([ft_curve(ds, mo, rp, "fullft", "f1_macro")[i][0] for rp in RPS]))
        note = ""
        if KNUM.get(k_ft, 9999) < KNUM.get(k_ro, 9999):
            note = f"  -> sim reaches full-real EARLIER (k{k_ft} vs k{k_ro})"
        print(f"  {mo:13s} full-real f1={ceil:.3f} | real_only matches @k={k_ro:4s} | sim->ft matches @k={k_ft:4s}{note}")

# extra robust-metric digest for the weak-test datasets
for metric in ["accuracy", "f1_weighted"]:
    print(f"\n================ [WEAK-TEST robust] DIGEST {metric}: best sim->ft - real_only ================")
    for ds in sorted(WEAK):
        print(f"\n--- {ds} ---")
        print("model".ljust(13) + "".join(k.rjust(9) for k in KS))
        for mo in MODELS:
            ro = [v[0] for v in ro_curve(ds, mo, metric)]
            best_ff = [np.nanmax([ft_curve(ds, mo, rp, "fullft", metric)[i][0] for rp in RPS]) for i in range(len(KS))]
            deltas = [(bf - r) if not (np.isnan(bf) or np.isnan(r)) else np.nan for bf, r in zip(best_ff, ro)]
            print(mo.ljust(13) + "".join((f"{d:+.3f}" if not np.isnan(d) else "   nan").rjust(9) for d in deltas))

print("\n[agg] done.")
