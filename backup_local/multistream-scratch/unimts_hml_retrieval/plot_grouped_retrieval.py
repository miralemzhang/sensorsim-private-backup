"""Two grouped-bar figures: duplicate-aware IMU→Text R@1 and R@10.

Each figure has three clusters (exp | from-scratch | repro) sharing a y-axis.
HML identity-test, N=4384, first native caption. Official published ckpt omitted
(trained on full HML including test).
"""
from pathlib import Path

import matplotlib.pyplot as plt
import numpy as np

OUT = Path("/work/hdd/bgbj/miralemzhang/multistream-scratch/unimts_hml_retrieval/out")

# duplicate-aware IMU→Text, percent
EXP = [
    ("exp0_d1", 1.391, 5.452),
    ("exp0_d10", 1.551, 5.474),
    ("exp0_d30", 1.209, 4.380),
    ("exp1_d1", 3.513, 13.047),
    ("exp1_d10", 3.718, 13.572),
    ("exp1_d30", 3.399, 11.633),
    ("exp2_d1", 6.022, 18.910),
    ("exp2_d1_ev", 5.817, 19.047),
]
SCRATCH = [
    ("tinyhar_acc", 3.467, 13.709),
    ("tinyhar_accgyro", 3.239, 13.390),
    ("cnn1d_acc", 4.699, 17.701),
    ("cnn1d_accgyro", 5.338, 20.370),
    ("transformer_acc", 5.064, 17.838),
    ("transformer_accgyro", 4.608, 18.066),
]
REPRO = [
    ("ep10", 1.665, 6.432),
    ("ep20", 1.916, 8.896),
    ("ep30", 2.851, 11.382),
    ("ep40", 3.330, 14.051),
    ("ep50", 3.536, 14.165),
    ("ep60", 2.623, 10.880),
    ("ep70", 3.650, 13.116),
    ("ep80", 3.946, 16.286),
    ("ep90", 3.307, 13.458),
    ("ep100", 4.334, 14.416),
    ("best_loss", 3.399, 13.504),
]

GROUPS = [
    ("exp", EXP, "#3d7a8c"),
    ("from-scratch", SCRATCH, "#c47b3a"),
    ("repro", REPRO, "#5c6b7a"),
]


def _style(ax):
    ax.spines["top"].set_visible(False)
    ax.spines["right"].set_visible(False)
    ax.tick_params(axis="x", labelrotation=55, labelsize=8)
    ax.tick_params(axis="y", labelsize=9)
    ax.set_axisbelow(True)
    ax.yaxis.grid(True, linewidth=0.6, color="#d0d0d0")


def plot_metric(metric_idx: int, ylabel: str, ymax: float, stem: str):
    fig, axes = plt.subplots(
        1,
        3,
        figsize=(13.6, 4.4),
        sharey=True,
        gridspec_kw={"width_ratios": [len(EXP), len(SCRATCH), len(REPRO)]},
        constrained_layout=True,
    )
    for ax, (title, rows, color) in zip(axes, GROUPS):
        labels = [r[0] for r in rows]
        vals = [r[metric_idx] for r in rows]
        x = np.arange(len(labels))
        bars = ax.bar(x, vals, color=color, width=0.78, zorder=2)
        ax.set_xticks(x, labels)
        ax.set_title(title, fontsize=11, pad=8)
        ax.set_xlim(-0.7, len(labels) - 0.3)
        ax.set_ylim(0, ymax)
        _style(ax)
        for bar, v in zip(bars, vals):
            ax.text(
                bar.get_x() + bar.get_width() / 2,
                bar.get_height() + ymax * 0.015,
                f"{v:.2f}",
                ha="center",
                va="bottom",
                fontsize=6.5,
                color="#333333",
            )
    axes[0].set_ylabel(ylabel, fontsize=10)
    fig.suptitle(
        "HML identity-test · N=4384 · first native caption · IMU→Text (duplicate-aware)",
        fontsize=10,
        y=1.02,
    )
    for ext in ("png", "pdf"):
        dest = OUT / f"{stem}.{ext}"
        fig.savefig(dest, dpi=200, bbox_inches="tight")
        print("wrote", dest)
    plt.close(fig)


def main():
    OUT.mkdir(parents=True, exist_ok=True)
    plot_metric(1, "R@1 (%)", 7.2, "hml_identity_test_r1")
    plot_metric(2, "R@10 (%)", 23.0, "hml_identity_test_r10")


if __name__ == "__main__":
    main()
