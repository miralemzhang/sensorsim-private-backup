"""Grouped bar charts: joint_random / joint_6x vs official_repro/best_loss.

Same layout as hml3d_proto/train/plot_exp_bars.py and
unimts_official_repro/code/plot_eval18_paper_repro_prevbest.py:
18 HAR datasets + AVERAGE, rotated value labels, dashed AVERAGE separator.
"""
from __future__ import annotations

import os
import re

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt
import numpy as np

LOG = "/work/nvme/besp/miralemzhang/joint_code/logs/joint_har_3073219.out"
OUT_DIR = "/work/nvme/besp/miralemzhang/joint_code/figs"

DS = [
    "Opp_g", "UCIHAR", "MotionSense", "w-HAR", "Shoaib", "har70plus", "realworld",
    "TNDA-HAR", "PAMAP", "USCHAD", "Mhealth", "Harth", "ut-complex", "Wharf",
    "WISDM", "DSADS", "UTD-MHAD", "MMAct",
]
WHICH = ["best_map", "best_auroc", "best_r1", "best_r10", "best_loss"]
WHICH_COLOR = {
    "best_map": "#2a9d8f",
    "best_auroc": "#e9c46a",
    "best_r1": "#f4a261",
    "best_r10": "#e76f51",
    "best_loss": "#457b9d",
}
# official_repro/best_loss, job 3062770
OFFICIAL = np.array([
    0.5176, 0.3865, 0.5252, 0.5902, 0.5247, 0.6136, 0.3360, 0.2750, 0.4466,
    0.2718, 0.6159, 0.6172, 0.3069, 0.2727, 0.2716, 0.3026, 0.1302, 0.1544,
])
BASELINE_COLOR = "#4d4d4d"
HEAD_RE = re.compile(r"#+\s+([\w\-]+):\s+inputs=")
ROW_RE = re.compile(
    r"^(\S+)/(\S+)\s+([\d.]+)\s+([\d.]+)\s+([\d.]+)\s+([\d.]+)\s+([\d.]+)"
)


def parse_log(path):
    out = {}
    cur = None
    with open(path) as f:
        for line in f:
            h = HEAD_RE.search(line)
            if h:
                cur = h.group(1)
                continue
            r = ROW_RE.match(line.strip())
            if r and cur is not None:
                tag, which, acc = r.group(1), r.group(2), float(r.group(3))
                out.setdefault(tag, {}).setdefault(cur, {})[which] = acc
    return out


def _annotate(ax, bars, heights, fontsize=5):
    for r, h in zip(bars, heights):
        ax.text(
            r.get_x() + r.get_width() / 2,
            h + 0.005,
            f"{h:.2f}",
            ha="center",
            va="bottom",
            fontsize=fontsize,
            rotation=90,
        )


def plot_one_tag(tag, per_ds, out_dir):
    labels = DS + ["AVERAGE"]
    x = np.arange(len(labels))
    base = np.append(OFFICIAL, OFFICIAL.mean())
    series = [("official_repro/best_loss", BASELINE_COLOR, base)]
    for which in WHICH:
        vals = np.array([per_ds[d][which] for d in DS], dtype=float)
        series.append((which, WHICH_COLOR[which], np.append(vals, vals.mean())))

    n = len(series)
    w = 0.86 / n
    fig, ax = plt.subplots(figsize=(19, 7))
    for i, (name, color, heights) in enumerate(series):
        offset = (i - (n - 1) / 2) * w
        edge = "black" if i == 0 else "none"
        bars = ax.bar(
            x + offset,
            heights,
            w,
            color=color,
            label=f"{name}  (avg {heights[-1]*100:.1f}%)" if i == 0 else name,
            edgecolor=edge,
            linewidth=0.4,
        )
        _annotate(ax, bars, heights, fontsize=5)

    ax.axvline(len(DS) - 0.5, color="gray", ls="--", lw=1, alpha=0.6)
    ax.set_xticks(x)
    xt = ax.set_xticklabels(labels, rotation=40, ha="right", fontsize=10)
    xt[-1].set_fontweight("bold")
    ax.set_ylabel("zero-shot accuracy", fontsize=12)
    ax.set_ylim(0, max(h.max() for _, _, h in series) + 0.12)
    ax.set_title(
        f"{tag} vs official_repro/best_loss: zero-shot accuracy on 18 HAR datasets",
        fontsize=14,
    )
    ax.legend(fontsize=10, loc="upper right", ncol=3)
    ax.grid(axis="y", alpha=0.3)
    fig.tight_layout()
    out = os.path.join(out_dir, f"bars_{tag}_18ds.png")
    fig.savefig(out, dpi=140)
    plt.close(fig)
    print("saved:", out)


def plot_head_to_head(data, out_dir):
    # each joint run's best MACRO ckpt vs the locked official baseline
    rand = np.array([data["joint_random_0901"][d]["best_r10"] for d in DS])
    six = np.array([data["joint_6x_0901"][d]["best_r1"] for d in DS])
    labels = DS + ["AVERAGE"]
    off = np.append(OFFICIAL, OFFICIAL.mean())
    rand = np.append(rand, rand.mean())
    six = np.append(six, six.mean())
    x = np.arange(len(labels))
    w = 0.27
    fig, ax = plt.subplots(figsize=(18, 7))
    b1 = ax.bar(
        x - w, off, w, color="#4d4d4d",
        label="Official-pipeline repro best_loss  (avg %.1f%%)" % (off[-1] * 100),
    )
    b2 = ax.bar(
        x, rand, w, color="#457b9d",
        label="joint_random_0901 / best_r10  (avg %.1f%%)" % (rand[-1] * 100),
    )
    b3 = ax.bar(
        x + w, six, w, color="#2a9d8f",
        label="joint_6x_0901 / best_r1  (avg %.1f%%)" % (six[-1] * 100),
    )
    ax.axvline(len(DS) - 0.5, color="gray", ls="--", lw=1, alpha=0.6)
    for bars in (b1, b2, b3):
        _annotate(ax, bars, [r.get_height() for r in bars], fontsize=6.5)
    ax.set_xticks(x)
    xt = ax.set_xticklabels(labels, rotation=40, ha="right", fontsize=10)
    xt[-1].set_fontweight("bold")
    ax.set_ylabel("zero-shot accuracy", fontsize=12)
    ax.set_ylim(0, max(off.max(), rand.max(), six.max()) + 0.12)
    ax.set_title(
        "Zero-shot accuracy on 18 HAR datasets\n"
        "Official-pipeline repro best_loss vs joint PPDA+HML sim (best ckpt each)",
        fontsize=13,
    )
    ax.legend(fontsize=10, loc="upper right")
    ax.grid(axis="y", alpha=0.3)
    fig.tight_layout()
    out = os.path.join(out_dir, "bars_joint_vs_official_repro.png")
    fig.savefig(out, dpi=140)
    plt.close(fig)
    print("saved:", out)
    print("macros official %.4f random_r10 %.4f 6x_r1 %.4f" % (
        off[-1], rand[-1], six[-1]))


def main():
    os.makedirs(OUT_DIR, exist_ok=True)
    data = parse_log(LOG)
    for tag in ("joint_random_0901", "joint_6x_0901"):
        plot_one_tag(tag, data[tag], OUT_DIR)
    plot_head_to_head(data, OUT_DIR)


if __name__ == "__main__":
    main()
