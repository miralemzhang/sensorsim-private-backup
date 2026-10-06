#!/usr/bin/env python3
"""Overlay probe18 + kfill methods on official k-shot curves.

Black = real-only 3-seed mean ±1σ
Blue  = official vanilla sim PT (cap=26464) → real k-shot full-ft, seed 0
Colored = this-round methods. Solid+filled = official pool; dotted+open = paper pool.
Markers only at k that were actually run. Missing k are not interpolated as measurements
(the line only connects measured k of the same series).
"""
from __future__ import annotations

import csv
import json
import math
import os
import re

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt
import numpy as np

CSV = "/work/hdd/bgbj/miralemzhang/multistream_scratch_out/ptft_fixed26464/figs/kshot_fixed26464.csv"
PROBE = "/work/hdd/bgbj/miralemzhang/multistream_scratch_out/ptft_probe18"
KFILL = "/work/hdd/bgbj/miralemzhang/multistream_scratch_out/ptft_kfill"
OUT_DIRS = [
    "/work/hdd/bgbj/miralemzhang/multistream_scratch_out/ptft_kfill/figs",
    "/work/hdd/bgbj/miralemzhang/multistream_scratch_out/ptft_probe18/figs",
]
KS = ["1", "2", "5", "10", "20", "full"]
K2I = {k: i for i, k in enumerate(KS)}
NAN = float("nan")

PANELS = [
    ("w-HAR · Transformer", "whar", "transformer", "whar_transformer"),
    ("har70plus · Transformer", "har70plus", "transformer", "har70plus_transformer"),
    ("RealWorld · Attend", "realworld", "attend", "realworld_attend"),
]
OPP = ("Opp_g · Attend", "opp_g", "attend", "opp_g_attend")

RE_A = re.compile(
    r"^(official|paper)/A/ft_(whar|har70plus|realworld|opp_g)_"
    r"(transformer|attend)_k(1|2|5|10|20|full)_(keephead|disclr|keephead_disclr)_s0$"
)
RE_B = re.compile(
    r"^(official|paper)/B/ft_(whar|har70plus|realworld|opp_g)_"
    r"(transformer|attend)_k(1|2|5|10|20|full)_senaug_s0$"
)
METH_A = {"keephead": "keep", "disclr": "disc", "keephead_disclr": "both"}


def f1_of(path: str) -> float | None:
    p = os.path.join(path, "metadata.json")
    if not os.path.isfile(p):
        return None
    try:
        v = json.load(open(p)).get("metrics", {}).get("f1_macro")
        x = float(v)
    except Exception:
        return None
    return x if math.isfinite(x) else None


def empty_arr() -> np.ndarray:
    return np.full(len(KS), NAN)


def load_csv_baselines() -> dict:
    out = {}
    with open(CSV) as f:
        for row in csv.DictReader(f):
            key = (row["dataset"], row["model"])
            if key not in out:
                out[key] = {
                    "ro": empty_arr(),
                    "ro_std": empty_arr(),
                    "vanilla": empty_arr(),
                }
            i = K2I[row["k"]]
            out[key]["ro"][i] = float(row["ro_mean"])
            out[key]["ro_std"][i] = float(row["ro_std"])
            out[key]["vanilla"][i] = float(row["ft"])
    return out


def harvest(root: str, store: dict) -> None:
    if not os.path.isdir(root):
        return
    for dp, _, fs in os.walk(root):
        if "metadata.json" not in fs:
            continue
        tag = os.path.relpath(dp, root)
        m = RE_A.match(tag) or RE_B.match(tag)
        if not m:
            continue
        v = f1_of(dp)
        if v is None:
            raise SystemExit(f"bad f1 {root}/{tag}")
        eng, ds, model, k = m.group(1), m.group(2), m.group(3), m.group(4)
        meth = "baug" if tag.startswith(f"{eng}/B/") else METH_A[m.group(5)]
        key = (eng, ds, model, meth)
        if key not in store:
            store[key] = empty_arr()
        i = K2I[k]
        prev = store[key][i]
        if math.isfinite(prev) and abs(prev - v) > 1e-9:
            raise SystemExit(f"conflict {key} k={k}: {prev} vs {v}")
        store[key][i] = v


def panel_data(baselines, probes, ds, model) -> dict:
    b = baselines[(ds, model)]
    d = {
        "ro": b["ro"].copy(),
        "ro_std": b["ro_std"].copy(),
        "vanilla": b["vanilla"].copy(),
    }
    for eng in ("official", "paper"):
        for meth in ("keep", "disc", "both", "baug"):
            d[f"{eng}_{meth}"] = probes.get((eng, ds, model, meth), empty_arr()).copy()
    return d


def plot_measured(ax, x, y, **kw):
    m = np.isfinite(y)
    if not np.any(m):
        return False
    ax.plot(x[m], y[m], **kw)
    return True


def draw(ax, title, d):
    x = np.arange(len(KS), dtype=float)
    ax.fill_between(
        x,
        d["ro"] - d["ro_std"],
        d["ro"] + d["ro_std"],
        color="#111827",
        alpha=0.10,
        linewidth=0,
        zorder=0,
    )
    ax.plot(
        x,
        d["ro"],
        color="#111827",
        lw=2.0,
        marker="o",
        ms=5,
        label="real-only (black)",
        zorder=2,
    )
    ax.plot(
        x,
        d["vanilla"],
        color="#2563eb",
        lw=2.0,
        marker="o",
        ms=5,
        label="vanilla PT→FT · official",
        zorder=2,
    )
    series = [
        ("official_keep", "keep-head · official", "#d97706", "s", "-", "full", 0.0),
        ("paper_keep", "keep-head · paper", "#d97706", "s", ":", "none", 0.10),
        ("official_disc", "disc-LR · official", "#7c3aed", "^", "-", "full", 0.0),
        ("paper_disc", "disc-LR · paper", "#7c3aed", "^", ":", "none", 0.10),
        ("official_both", "keep+disc · official", "#15803d", "o", "-", "full", 0.0),
        ("paper_both", "keep+disc · paper", "#15803d", "o", ":", "none", 0.10),
        ("official_baug", "B sim-aug · official", "#be123c", "D", "--", "full", 0.0),
        ("paper_baug", "B sim-aug · paper", "#be123c", "D", ":", "none", 0.10),
    ]
    for key, lab, color, mk, ls, mfc, dx in series:
        plot_measured(
            ax,
            x + dx,
            d[key],
            color=color,
            lw=1.6,
            ls=ls,
            marker=mk,
            ms=6.5,
            label=lab,
            mfc=color if mfc == "full" else "white",
            mec=color,
            mew=1.5,
            zorder=3,
        )
    ax.set_xticks(x, KS)
    ax.set_ylim(0.0, 1.0)
    ax.set_ylabel("test f1_macro")
    ax.set_xlabel("k")
    ax.set_title(title)
    ax.set_axisbelow(True)
    ax.grid(True, axis="y", color="#e5e7eb", lw=0.8)


def save_csv(path, baselines, probes, specs):
    rows = []
    for title, ds, model, slug in specs:
        b = baselines[(ds, model)]
        for i, k in enumerate(KS):
            row = {
                "panel": title,
                "dataset": ds,
                "model": model,
                "k": k,
                "ro_mean": b["ro"][i],
                "ro_std": b["ro_std"][i],
                "vanilla_official": b["vanilla"][i],
            }
            for eng in ("official", "paper"):
                for meth in ("keep", "disc", "both", "baug"):
                    arr = probes.get((eng, ds, model, meth), empty_arr())
                    v = arr[i]
                    row[f"{eng}_{meth}"] = "" if not math.isfinite(v) else f"{v:.6f}"
            rows.append(row)
    fields = list(rows[0].keys())
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=fields)
        w.writeheader()
        w.writerows(rows)


def merge_legend(axes):
    handles, labels = [], []
    seen = set()
    for ax in np.atleast_1d(axes).ravel():
        h, l = ax.get_legend_handles_labels()
        for hh, ll in zip(h, l):
            if ll not in seen:
                handles.append(hh)
                labels.append(ll)
                seen.add(ll)
    return handles, labels


def main():
    baselines = load_csv_baselines()
    probes = {}
    harvest(PROBE, probes)
    harvest(KFILL, probes)

    specs3 = PANELS
    specs4 = PANELS + [OPP]
    for spec in specs4:
        _title, ds, model, _slug = spec
        assert (ds, model) in baselines, (ds, model)

    for out_dir in OUT_DIRS:
        os.makedirs(out_dir, exist_ok=True)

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

    cells3 = [(t, panel_data(baselines, probes, ds, mo)) for t, ds, mo, _ in specs3]
    fig, axes = plt.subplots(1, 3, figsize=(13.6, 5.35), sharey=True)
    for ax, (title, d) in zip(axes, cells3):
        draw(ax, title, d)
    fig.subplots_adjust(left=0.055, right=0.99, top=0.70, bottom=0.18, wspace=0.14)
    handles, labels = merge_legend(axes)
    fig.legend(
        handles,
        labels,
        loc="upper center",
        ncol=5,
        frameon=False,
        bbox_to_anchor=(0.5, 0.955),
        columnspacing=1.1,
        handletextpad=0.4,
    )
    fig.suptitle(
        "Official vs paper-only · seed=0 probes overlaid on k-shot curves",
        y=0.995,
        fontsize=12,
    )
    fig.text(
        0.5,
        0.02,
        "Black: real-only 3-seed mean ±1σ.  Blue: official sim PT (cap=26464) → real k-shot full-ft, seed=0.  "
        "Solid+filled = official (probe18 A/B + kfill).  Dotted+open = paper (probe18 A/B).  "
        "No paper vanilla k-shot curve.  Paper markers shifted +0.10 on x.",
        ha="center",
        va="bottom",
        fontsize=8,
        color="#4b5563",
    )
    combo_name = "kshot_probe_whar_har70_realworld.png"

    cells4 = [(t, panel_data(baselines, probes, ds, mo)) for t, ds, mo, _ in specs4]
    fig4, axes4 = plt.subplots(2, 2, figsize=(10.8, 8.2), sharey=True)
    for ax, (title, d) in zip(axes4.ravel(), cells4):
        draw(ax, title, d)
    fig4.subplots_adjust(left=0.07, right=0.99, top=0.80, bottom=0.10, wspace=0.16, hspace=0.32)
    h4, l4 = merge_legend(axes4)
    fig4.legend(
        h4,
        l4,
        loc="upper center",
        ncol=5,
        frameon=False,
        bbox_to_anchor=(0.5, 0.965),
        columnspacing=1.1,
        handletextpad=0.4,
    )
    fig4.suptitle(
        "Official vs paper-only · all probe cells (incl. Opp_g Attend k=5)",
        y=0.995,
        fontsize=12,
    )
    fig4.text(
        0.5,
        0.015,
        "Same encoding as the 3-panel figure. Opp_g has A only (no B, no kfill). seed=0, cap=26464.",
        ha="center",
        va="bottom",
        fontsize=8,
        color="#4b5563",
    )

    written = []
    for out_dir in OUT_DIRS:
        p = os.path.join(out_dir, combo_name)
        fig.savefig(p, bbox_inches="tight", facecolor="white")
        written.append(p)
        p4 = os.path.join(out_dir, "kshot_probe_four_cells.png")
        fig4.savefig(p4, bbox_inches="tight", facecolor="white")
        written.append(p4)
        csvp = os.path.join(out_dir, "kshot_probe_overlay.csv")
        save_csv(csvp, baselines, probes, specs4)
        written.append(csvp)
    plt.close(fig)
    plt.close(fig4)

    slugs = {t: slug for t, ds, mo, slug in specs4}
    for title, d in cells4:
        fig, ax = plt.subplots(figsize=(7.4, 4.3))
        draw(ax, title, d)
        ax.legend(
            loc="center left",
            bbox_to_anchor=(1.02, 0.5),
            frameon=False,
            fontsize=7.5,
        )
        fig.tight_layout()
        for out_dir in OUT_DIRS:
            p = os.path.join(out_dir, f"kshot_probe_{slugs[title]}.png")
            fig.savefig(p, bbox_inches="tight", facecolor="white")
            written.append(p)
        plt.close(fig)

    print("probe series (finite k):")
    for key in sorted(probes):
        arr = probes[key]
        pts = [(KS[i], float(arr[i])) for i in range(len(KS)) if math.isfinite(arr[i])]
        print(key, pts)
    print("wrote")
    for p in written:
        print(p, os.path.getsize(p))


if __name__ == "__main__":
    main()
