"""HML identity-test retrieval: official_repro | d1rand.

Duplicate-aware IMU→Text R@1 / R@10 / R@20. Same style as
plot_joint_retrieval_bars.py (repro | random | 6x).
"""
from __future__ import annotations

import os

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt
import numpy as np

OUT_DIR = "/work/nvme/besp/miralemzhang/joint_code/figs"
OUT_PNG = os.path.join(OUT_DIR, "hml_retrieval_repro_d1rand.png")

# (label, R@1, R@10, R@20) — same numbers as hml_retrieval_repro_rand_6x.png
REPRO = [
    ("best_loss", 3.40, 13.5, 21.2),
    ("epoch_90", 3.31, 13.5, 20.7),
]
# joint_d1rand_0904, job 3087417, ranked by dup R@1
D1RAND = [
    ("last", 6.43, 20.2, 30.0),
    ("map", 6.34, 20.1, 29.7),
    ("auroc", 6.02, 18.2, 28.4),
    ("loss", 5.86, 19.6, 29.8),
    ("r1", 5.79, 19.7, 28.5),
]

GROUPS = [
    ("official_repro", REPRO),
    ("d1rand", D1RAND),
]
METRIC_COLORS = ("#4d4d4d", "#457b9d", "#2a9d8f")
METRIC_NAMES = ("R@1", "R@10", "R@20")
YMAX = 34.0


def main():
    os.makedirs(OUT_DIR, exist_ok=True)
    fig, axes = plt.subplots(
        1,
        2,
        figsize=(9.6, 4.2),
        sharey=True,
        gridspec_kw={"width_ratios": [len(g[1]) for g in GROUPS]},
        constrained_layout=True,
    )
    n_m = 3
    w = 0.72 / n_m
    for ax, (title, rows) in zip(axes, GROUPS):
        labels = [r[0] for r in rows]
        x = np.arange(len(labels))
        for i, (name, color) in enumerate(zip(METRIC_NAMES, METRIC_COLORS)):
            vals = [r[i + 1] for r in rows]
            offset = (i - (n_m - 1) / 2) * w
            bars = ax.bar(
                x + offset,
                vals,
                w,
                color=color,
                label=name if ax is axes[0] else None,
                zorder=2,
            )
            for bar, v in zip(bars, vals):
                ax.text(
                    bar.get_x() + bar.get_width() / 2,
                    bar.get_height() + 0.45,
                    f"{v:.1f}",
                    ha="center",
                    va="bottom",
                    fontsize=7,
                    color="#333333",
                    rotation=90,
                )
        ax.set_xticks(x, labels, fontsize=9)
        ax.set_title(title, fontsize=11, pad=8)
        ax.set_xlim(-0.55, len(labels) - 0.45)
        ax.set_ylim(0, YMAX)
        if title == "official_repro":
            ax.set_facecolor("#ececec")
        ax.spines["top"].set_visible(False)
        ax.spines["right"].set_visible(False)
        ax.set_axisbelow(True)
        ax.yaxis.grid(True, linewidth=0.6, color="#d0d0d0")
        ax.tick_params(axis="y", labelsize=9)
    axes[0].set_ylabel("recall (%)", fontsize=10)
    fig.legend(
        loc="upper center",
        ncol=3,
        frameon=False,
        bbox_to_anchor=(0.5, 1.08),
        fontsize=10,
    )
    fig.suptitle(
        "HML identity-test · N=4384 · first native caption · IMU→Text (duplicate-aware)",
        fontsize=10,
        y=1.14,
    )
    fig.savefig(OUT_PNG, dpi=200, bbox_inches="tight")
    plt.close(fig)
    print("saved", OUT_PNG)


if __name__ == "__main__":
    main()
