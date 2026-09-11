"""S5 -- visualize IMU generated from PPDA-D + sampled B/P/H/E.

Produces conference-style figures under ``ppda/figures/``:

* ``fig_signals_<dataset>.png``  -- multi-IMU acc/gyro time series (one draw).
* ``fig_domainrand_<dataset>.png`` -- one IMU across N random B/P/H/E draws,
  showing the augmentation diversity from a single real motion clip.
* ``fig_overview.png`` -- IMU count / sample rate / clip length per dataset.

Run:
    PYTHONPATH=SensorSim python -m engines.wimusim.ppda.viz_ppda_d
"""
from __future__ import annotations

from pathlib import Path

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt
import numpy as np

from .generator import WIMUSimPPDAEngine
from .index import Segment, build_segments
from .loader import list_members, load

FIG_DIR = Path(__file__).resolve().parent / "figures"
FIG_DIR.mkdir(exist_ok=True)

# Representative IMUs per dataset (kept small for legibility).
REP_IMUS = {
    "realdisp": ["BACK", "RLA", "LLA", "RT"],
    "realworld": ["WST", "LUA", "LLA", "LSH"],
    "mmfit": ["SWR", "SWL"],
}
# Preferred activity to showcase (falls back to the first segment).
PREFERRED_LABEL = {"realdisp": "Walking"}
AXIS_COLORS = ["#d1495b", "#00798c", "#edae49"]  # x, y, z
DRAW_COLORS = ["#2e4057", "#e07a5f", "#3d8361"]

plt.rcParams.update({
    "font.family": "DejaVu Sans",
    "font.size": 9,
    "axes.spines.top": False,
    "axes.spines.right": False,
    "axes.grid": True,
    "grid.alpha": 0.25,
    "grid.linewidth": 0.5,
    "figure.dpi": 130,
})


def _pick_segment(ds: str) -> tuple[object, Segment]:
    """Load a recording for ``ds`` and pick a representative labelled segment."""
    for m in list_members(ds):
        pp = load(m)
        segs = build_segments(pp)
        if not segs:
            continue
        pref = PREFERRED_LABEL.get(ds)
        if pref:
            for s in segs:
                if s.label == pref:
                    return pp, s
        return pp, segs[0]
    raise RuntimeError(f"no usable segment for {ds}")


def _window(seg: Segment, seconds: float, offset_s: float = 0.0) -> Segment:
    """Clamp a segment to a short window for legible plotting."""
    n = int(round(seconds * seg.sample_rate))
    off = int(round(offset_s * seg.sample_rate))
    start = seg.start + off
    end = min(start + n, seg.end)
    return Segment(seg.dataset, seg.member, seg.clip_id, seg.activity_id,
                   seg.label, start, end, seg.sample_rate)


def plot_signals(eng, pp, seg: Segment, out: Path) -> None:
    """Multi-IMU acc + gyro time series for a single generation draw."""
    res = eng.generate(pp, seg, seed=0)
    t = res.time
    imus = [i for i in REP_IMUS[seg.dataset] if f"{i}_acc_x" in res.signals]

    nrow = len(imus)
    fig, axes = plt.subplots(nrow, 2, figsize=(10, 1.7 * nrow + 0.6),
                             squeeze=False, sharex=True)
    for r, imu in enumerate(imus):
        for c, (sensor, unit) in enumerate([("acc", "m/s$^2$"), ("gyro", "rad/s")]):
            ax = axes[r][c]
            stacked = []
            for k, axis in enumerate("xyz"):
                sig = res.signals[f"{imu}_{sensor}_{axis}"]
                stacked.append(sig)
                ax.plot(t, sig, color=AXIS_COLORS[k], lw=0.8, label=axis)
            # Robust y-limits: keep every sample plotted but stop a rare
            # single-frame fitted-D spike from squashing the whole trace.
            flat = np.concatenate(stacked)
            lo, hi = np.percentile(flat, [0.5, 99.5])
            pad = 0.15 * (hi - lo + 1e-6)
            ax.set_ylim(lo - pad, hi + pad)
            if r == 0:
                ax.set_title(f"{sensor.upper()}", fontsize=10, weight="bold")
            ax.set_ylabel(f"{imu}\n({unit})", fontsize=8)
            if r == nrow - 1:
                ax.set_xlabel("time (s)")
            if r == 0 and c == 1:
                ax.legend(ncol=3, fontsize=7, loc="upper right", frameon=False)

    fig.suptitle(
        f"WIMUSim (PPDA-D) — {seg.dataset} · {seg.label} · "
        f"{seg.sample_rate:.0f} Hz · {seg.duration_s:.1f} s · {len(imus)} IMUs",
        fontsize=11, weight="bold",
    )
    fig.tight_layout(rect=(0, 0, 1, 0.97))
    fig.savefig(out, bbox_inches="tight")
    plt.close(fig)
    print(f"  saved {out.name}  ({nrow} IMUs, {seg.n_frames} frames)")


def plot_domain_randomization(eng, pp, seg: Segment, out: Path,
                              n_draws: int = 3) -> None:
    """One IMU's acc across N random B/P/H/E draws of the SAME motion clip."""
    results = eng.generate_draws(seg, n_draws=n_draws, base_seed=0, pp=pp)
    imu = REP_IMUS[seg.dataset][0]
    t = results[0].time

    fig, axes = plt.subplots(3, 1, figsize=(10, 5.4), sharex=True)
    handles, labels = [], []
    for k, axis in enumerate("xyz"):
        ax = axes[k]
        stacked = []
        for d, res in enumerate(results):
            p = res.parameters_used
            sig = res.signals[f"{imu}_acc_{axis}"]
            stacked.append(sig)
            line, = ax.plot(t, sig, color=DRAW_COLORS[d % len(DRAW_COLORS)], lw=0.8)
            if k == 0:
                handles.append(line)
                labels.append(f"draw {d}: scale={p['body_scale']:.2f}, "
                              f"σa={p['acc_sigma']:.02f}, σg={p['gyro_sigma']:.02f}")
        flat = np.concatenate(stacked)
        lo, hi = np.percentile(flat, [0.5, 99.5])
        pad = 0.15 * (hi - lo + 1e-6)
        ax.set_ylim(lo - pad, hi + pad)
        ax.set_ylabel(f"acc {axis} (m/s$^2$)")
    axes[-1].set_xlabel("time (s)")
    # Legend on its own strip below the title so it never covers the traces.
    fig.legend(handles, labels, loc="upper center", bbox_to_anchor=(0.5, 0.925),
               ncol=3, fontsize=7, frameon=False)
    fig.suptitle(
        f"Domain randomization — {seg.dataset} · {seg.label} · IMU {imu}\n"
        f"one PPDA motion clip → {n_draws} sampled B/P/H/E variants",
        fontsize=11, weight="bold",
    )
    fig.tight_layout(rect=(0, 0, 1, 0.9))
    fig.savefig(out, bbox_inches="tight")
    plt.close(fig)
    print(f"  saved {out.name}  ({n_draws} draws of IMU {imu})")


def plot_overview(stats: list[dict], out: Path) -> None:
    """Bar chart: IMU count, sample rate, showcased clip length per dataset."""
    ds = [s["dataset"] for s in stats]
    x = np.arange(len(ds))
    fig, axes = plt.subplots(1, 3, figsize=(10, 3))
    for ax, key, title, color in [
        (axes[0], "n_imus", "# IMUs", "#00798c"),
        (axes[1], "sample_rate", "Sample rate (Hz)", "#d1495b"),
        (axes[2], "duration_s", "Showcased clip (s)", "#edae49"),
    ]:
        vals = [s[key] for s in stats]
        bars = ax.bar(x, vals, color=color, width=0.6)
        ax.set_xticks(x)
        ax.set_xticklabels(ds, rotation=15)
        ax.set_title(title, fontsize=10, weight="bold")
        ax.grid(axis="x", visible=False)
        for b, v in zip(bars, vals):
            ax.text(b.get_x() + b.get_width() / 2, v, f"{v:g}",
                    ha="center", va="bottom", fontsize=8)
    fig.suptitle("PPDA-D generation — dataset overview",
                 fontsize=11, weight="bold")
    fig.tight_layout(rect=(0, 0, 1, 0.93))
    fig.savefig(out, bbox_inches="tight")
    plt.close(fig)
    print(f"  saved {out.name}")


def main() -> None:
    eng = WIMUSimPPDAEngine(device="cpu")
    stats = []
    for ds in ("realdisp", "realworld", "mmfit"):
        print(f"[{ds}]")
        pp, seg = _pick_segment(ds)
        vseg = _window(seg, seconds=8.0)
        plot_signals(eng, pp, vseg, FIG_DIR / f"fig_signals_{ds}.png")
        plot_domain_randomization(eng, pp, vseg,
                                  FIG_DIR / f"fig_domainrand_{ds}.png")
        stats.append({
            "dataset": ds,
            "n_imus": len(eng._imu_names(pp)),
            "sample_rate": seg.sample_rate,
            "duration_s": round(vseg.duration_s, 1),
        })
    plot_overview(stats, FIG_DIR / "fig_overview.png")
    print(f"\nAll figures in {FIG_DIR}")


if __name__ == "__main__":
    main()
