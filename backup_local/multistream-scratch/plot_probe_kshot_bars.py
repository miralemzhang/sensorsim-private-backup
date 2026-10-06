#!/usr/bin/env python3
"""3-panel bar chart: at each k, black=RO, blue=vanilla, green=best method > vanilla."""
from __future__ import annotations

import csv
import math
import os

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt
import numpy as np

SRC = "/work/hdd/bgbj/miralemzhang/multistream_scratch_out/ptft_kfill/figs/kshot_probe_overlay.csv"
OUT_DIRS = [
    "/work/hdd/bgbj/miralemzhang/multistream_scratch_out/ptft_kfill/figs",
    "/work/hdd/bgbj/miralemzhang/multistream_scratch_out/ptft_probe18/figs",
]
KS = ["1", "2", "5", "10", "20", "full"]
PANELS = [
    "w-HAR · Transformer",
    "har70plus · Transformer",
    "RealWorld · Attend",
]
METH_COLS = [
    ("official_keep", "off keep"),
    ("official_disc", "off disc"),
    ("official_both", "off both"),
    ("official_baug", "off B"),
    ("paper_keep", "paper keep"),
    ("paper_disc", "paper disc"),
    ("paper_both", "paper both"),
    ("paper_baug", "paper B"),
]
BLACK = "#111827"
BLUE = "#2563eb"
GREEN = "#15803d"


def parse_f(v: str) -> float:
    v = (v or "").strip()
    if not v:
        return float("nan")
    return float(v)


def load_panels() -> dict:
    out = {p: [] for p in PANELS}
    with open(SRC) as f:
        for row in csv.DictReader(f):
            if row["panel"] not in out:
                continue
            vanilla = parse_f(row["vanilla_official"])
            winners = []
            for col, lab in METH_COLS:
                x = parse_f(row[col])
                if math.isfinite(x) and math.isfinite(vanilla) and x > vanilla:
                    winners.append((x, lab))
            if winners:
                best_v = max(t[0] for t in winners)
                names = [lab for x, lab in winners if abs(x - best_v) <= 1e-12]
                green = best_v
                if len(names) == 1:
                    green_lab = names[0]
                elif all(n.startswith("off ") for n in names):
                    green_lab = "off " + "/".join(n[4:] for n in names)
                elif all(n.startswith("paper ") for n in names):
                    green_lab = "paper " + "/".join(n[6:] for n in names)
                else:
                    green_lab = "/".join(names)
            else:
                green = float("nan")
                green_lab = ""
            out[row["panel"]].append(
                {
                    "k": row["k"],
                    "ro": parse_f(row["ro_mean"]),
                    "ro_std": parse_f(row["ro_std"]),
                    "vanilla": vanilla,
                    "green": green,
                    "green_lab": green_lab,
                }
            )
    for p in PANELS:
        got = [r["k"] for r in out[p]]
        if got != KS:
            raise SystemExit(f"{p} k order {got}")
    return out


def draw(ax, title, rows):
    x = np.arange(len(KS), dtype=float)
    w = 0.24
    ro = np.array([r["ro"] for r in rows], float)
    van = np.array([r["vanilla"] for r in rows], float)
    grn = np.array([r["green"] for r in rows], float)
    ax.bar(
        x - w,
        ro,
        width=w,
        color=BLACK,
        label="real-only (black)",
        zorder=2,
    )
    ax.bar(
        x,
        van,
        width=w,
        color=BLUE,
        label="vanilla PT→FT (blue)",
        zorder=2,
    )
    gmask = np.isfinite(grn)
    if np.any(gmask):
        ax.bar(
            x[gmask] + w,
            grn[gmask],
            width=w,
            color=GREEN,
            label="best method > blue",
            zorder=2,
        )
        for i, r in enumerate(rows):
            if not math.isfinite(r["green"]):
                continue
            ax.text(
                x[i] + w,
                r["green"] + 0.02,
                r["green_lab"],
                ha="center",
                va="bottom",
                fontsize=7,
                color=GREEN,
            )
    ax.set_xticks(x, KS)
    ax.set_ylim(0.0, 1.05)
    ax.set_ylabel("test f1_macro")
    ax.set_xlabel("k")
    ax.set_title(title)
    ax.set_axisbelow(True)
    ax.grid(True, axis="y", color="#e5e7eb", lw=0.8)


def main():
    data = load_panels()
    plt.rcParams.update(
        {
            "font.size": 10,
            "axes.titlesize": 11,
            "axes.labelsize": 10,
            "legend.fontsize": 8,
            "figure.dpi": 140,
            "savefig.dpi": 160,
            "axes.spines.top": False,
            "axes.spines.right": False,
        }
    )
    fig, axes = plt.subplots(1, 3, figsize=(13.6, 5.15), sharey=True)
    for ax, title in zip(axes, PANELS):
        draw(ax, title, data[title])
    fig.subplots_adjust(left=0.055, right=0.99, top=0.78, bottom=0.16, wspace=0.12)
    handles, labels = axes[0].get_legend_handles_labels()
    # RealWorld / har70 also have green; merge
    seen = set(labels)
    for ax in axes[1:]:
        h, l = ax.get_legend_handles_labels()
        for hh, ll in zip(h, l):
            if ll not in seen:
                handles.append(hh)
                labels.append(ll)
                seen.add(ll)
    fig.legend(
        handles,
        labels,
        loc="upper center",
        ncol=3,
        frameon=False,
        bbox_to_anchor=(0.5, 0.955),
    )
    fig.suptitle(
        "Black / blue / best-above-blue  ·  same three cells as the k-shot overlay",
        y=0.995,
        fontsize=12,
    )
    fig.text(
        0.5,
        0.02,
        "Green = highest probe method strictly above official vanilla at that k "
        "(official + paper: keep-head / disc-LR / keep+disc / B sim-aug). "
        "Empty green slot = no run, or none beat blue. Label on the bar is the winning method.",
        ha="center",
        va="bottom",
        fontsize=8,
        color="#4b5563",
    )
    name = "kshot_probe_whar_har70_realworld_bars.png"
    csv_name = "kshot_probe_whar_har70_realworld_bars.csv"
    written = []
    for out_dir in OUT_DIRS:
        os.makedirs(out_dir, exist_ok=True)
        p = os.path.join(out_dir, name)
        fig.savefig(p, facecolor="white")
        written.append(p)
        csvp = os.path.join(out_dir, csv_name)
        with open(csvp, "w", newline="") as f:
            w = csv.DictWriter(
                f,
                fieldnames=["panel", "k", "ro", "vanilla", "green", "green_method"],
            )
            w.writeheader()
            for title in PANELS:
                for r in data[title]:
                    w.writerow(
                        {
                            "panel": title,
                            "k": r["k"],
                            "ro": f"{r['ro']:.6f}",
                            "vanilla": f"{r['vanilla']:.6f}",
                            "green": ""
                            if not math.isfinite(r["green"])
                            else f"{r['green']:.6f}",
                            "green_method": r["green_lab"],
                        }
                    )
        written.append(csvp)
    plt.close(fig)
    print("winners")
    for title in PANELS:
        print(f"--- {title} ---")
        for r in data[title]:
            g = "empty" if not math.isfinite(r["green"]) else f"{r['green']:.4f} ({r['green_lab']})"
            print(f"  k={r['k']:>4}  RO={r['ro']:.4f}  blue={r['vanilla']:.4f}  green={g}")
    print("wrote")
    for p in written:
        print(p, os.path.getsize(p))


if __name__ == "__main__":
    main()
