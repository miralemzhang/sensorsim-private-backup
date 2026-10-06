"""exp2 grouped bar charts (same convention as hml3d_proto/train/plot_exp_bars.py).

One figure per exp2 config:
  A = hml_exp2_d1     (val_mode=step,  text-aug)
  B = hml_exp2_d1_ev  (val_mode=epoch full-val, text-aug)
Each figure: 18 HAR datasets + AVERAGE; bars = UniMTS baseline + the 5 checkpoints
picked by best_map/best_auroc/best_r1/best_r10/best_loss (legend = which metric).

exp2 HAS UniMTS-style text augmentation, so the fair baseline is UniMTS MAIN
(paper, with text aug; avg 43.5 == our official reproduction macro-acc 0.4346).

Reads the evaluate_via_official_22lk.py stdout log; writes PNGs to --out_dir.
Everything lives under /work/nvme to avoid the full /projects quota.
"""
from __future__ import annotations

import argparse
import os
import re

import numpy as np
import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt

DS = ["Opp_g", "UCIHAR", "MotionSense", "w-HAR", "Shoaib", "har70plus", "realworld",
      "TNDA-HAR", "PAMAP", "USCHAD", "Mhealth", "Harth", "ut-complex", "Wharf",
      "WISDM", "DSADS", "UTD-MHAD", "MMAct"]

WHICH = ["best_map", "best_auroc", "best_r1", "best_r10", "best_loss"]
WHICH_COLOR = {
    "best_map":   "#2a9d8f",
    "best_auroc": "#e9c46a",
    "best_r1":    "#f4a261",
    "best_r10":   "#e76f51",
    "best_loss":  "#457b9d",
}

# UniMTS paper main (WITH text aug), Acc %, column order == DS. avg 43.5;
# matches our official reproduction official_all18_3seed.json (macro-acc 0.4346).
UNIMTS_MAIN = [45.9, 35.2, 45.2, 59.0, 63.6, 68.2, 43.6, 59.1, 47.2, 30.5,
               70.7, 68.9, 34.8, 18.2, 27.8, 31.5, 22.8, 10.2]
BASELINE_COLOR = "#4d4d4d"

TAG_TITLE = {
    "hml_exp2_d1":    "hml_exp2_d1 (text-aug, val_mode=step)",
    "hml_exp2_d1_ev": "hml_exp2_d1_ev (text-aug, val_mode=epoch full-val)",
}

HEAD_RE = re.compile(r"#+\s+([\w\-]+):\s+inputs=")
ROW_RE = re.compile(r"^(\S+)/(\S+)\s+([\d.]+)\s+([\d.]+)\s+([\d.]+)\s+([\d.]+)\s+([\d.]+)")


def parse_logs(paths):
    out = {}
    for path in paths:
        cur = None
        for line in open(path):
            m = HEAD_RE.search(line)
            if m:
                cur = m.group(1); continue
            r = ROW_RE.match(line.strip())
            if r and cur is not None:
                tag, which, acc = r.group(1), r.group(2), float(r.group(3))
                out.setdefault(tag, {}).setdefault(cur, {})[which] = acc
    return out


def plot_one(tag, per_ds, out_dir):
    labels = DS + ["AVERAGE"]
    x = np.arange(len(labels))
    base = np.array(UNIMTS_MAIN, dtype=float) / 100.0
    base = np.append(base, np.nanmean(base))

    series = [("UniMTS (paper main, w/ text aug)", BASELINE_COLOR, base)]
    for which in WHICH:
        vals = np.array([per_ds.get(d, {}).get(which, np.nan) for d in DS], dtype=float)
        vals = np.append(vals, np.nanmean(vals) if np.isfinite(vals).any() else np.nan)
        series.append((which, WHICH_COLOR[which], vals))

    n = len(series)
    w = 0.86 / n
    fig, ax = plt.subplots(figsize=(19, 7))
    for i, (name, color, heights) in enumerate(series):
        offset = (i - (n - 1) / 2) * w
        edge = "black" if i == 0 else "none"
        bars = ax.bar(x + offset, np.nan_to_num(heights), w, color=color,
                      label=name, edgecolor=edge, linewidth=0.4)
        for r, h in zip(bars, heights):
            if np.isfinite(h):
                ax.text(r.get_x() + r.get_width() / 2, h + 0.005, f"{h:.2f}",
                        ha="center", va="bottom", fontsize=5, rotation=90)

    ax.axvline(len(DS) - 0.5, color="gray", ls="--", lw=1, alpha=0.6)
    ax.set_xticks(x)
    xt = ax.set_xticklabels(labels, rotation=40, ha="right", fontsize=10)
    xt[-1].set_fontweight("bold")
    ax.set_ylabel("zero-shot accuracy", fontsize=12)
    ymax = np.nanmax([np.nanmax(h) for _, _, h in series])
    ax.set_ylim(0, (ymax if np.isfinite(ymax) else 1.0) + 0.12)
    avg = series and np.nanmean(np.array(UNIMTS_MAIN) / 100.0)
    ax.set_title(f"{TAG_TITLE.get(tag, tag)} vs UniMTS: zero-shot acc on 18 HAR datasets",
                 fontsize=14)
    ax.legend(fontsize=10, loc="upper right", ncol=6)
    ax.grid(axis="y", alpha=0.3)
    fig.tight_layout()
    out = os.path.join(out_dir, f"bars_{tag}_18ds.png")
    fig.savefig(out, dpi=140)
    plt.close(fig)
    print("saved:", os.path.abspath(out))


def plot_best_of5(data, out_dir):
    """Extra summary: UniMTS vs A(best-of-5) vs B(best-of-5) per dataset (+AVG)."""
    labels = DS + ["AVERAGE"]
    x = np.arange(len(labels))
    base = np.append(np.array(UNIMTS_MAIN, float) / 100.0,
                     np.nanmean(np.array(UNIMTS_MAIN, float) / 100.0))

    def best_of5(tag):
        v = [max(data.get(tag, {}).get(d, {}).get(w, np.nan) for w in WHICH) for d in DS]
        v = np.array(v, float)
        return np.append(v, np.nanmean(v))

    A = best_of5("hml_exp2_d1")
    B = best_of5("hml_exp2_d1_ev")
    series = [("UniMTS (paper main)", BASELINE_COLOR, base),
              ("exp2_d1 step (best-of-5)", "#e76f51", A),
              ("exp2_d1_ev epoch (best-of-5)", "#2a9d8f", B)]
    n = len(series); w = 0.86 / n
    fig, ax = plt.subplots(figsize=(19, 7))
    for i, (name, color, heights) in enumerate(series):
        offset = (i - (n - 1) / 2) * w
        edge = "black" if i == 0 else "none"
        bars = ax.bar(x + offset, np.nan_to_num(heights), w, color=color,
                      label=name, edgecolor=edge, linewidth=0.4)
        for r, h in zip(bars, heights):
            if np.isfinite(h):
                ax.text(r.get_x() + r.get_width() / 2, h + 0.005, f"{h:.2f}",
                        ha="center", va="bottom", fontsize=6, rotation=90)
    ax.axvline(len(DS) - 0.5, color="gray", ls="--", lw=1, alpha=0.6)
    ax.set_xticks(x)
    xt = ax.set_xticklabels(labels, rotation=40, ha="right", fontsize=10)
    xt[-1].set_fontweight("bold")
    ax.set_ylabel("zero-shot accuracy", fontsize=12)
    ax.set_ylim(0, 0.85)
    ax.set_title("exp2 (text-aug) best-of-5 vs UniMTS: zero-shot acc on 18 HAR datasets",
                 fontsize=14)
    ax.legend(fontsize=11, loc="upper right", ncol=3)
    ax.grid(axis="y", alpha=0.3)
    fig.tight_layout()
    out = os.path.join(out_dir, "bars_exp2_bestof5_vs_unimts_18ds.png")
    fig.savefig(out, dpi=140)
    plt.close(fig)
    print("saved:", os.path.abspath(out))


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--log", default="logs/eval18_exp2_2988133.out")
    ap.add_argument("--tags", nargs="+",
                    default=["hml_exp2_d1", "hml_exp2_d1_ev"])
    ap.add_argument("--out_dir", default="figs")
    args = ap.parse_args()
    os.makedirs(args.out_dir, exist_ok=True)
    data = parse_logs([args.log])
    for tag in args.tags:
        if tag not in data:
            print(f"[warn] no data for {tag}"); continue
        plot_one(tag, data[tag], args.out_dir)
    plot_best_of5(data, args.out_dir)


if __name__ == "__main__":
    main()
