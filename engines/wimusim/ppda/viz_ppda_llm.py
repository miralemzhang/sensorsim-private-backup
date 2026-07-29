"""Visualize IMU generated from PPDA-D with **LLM-sampled** B/P/H/E.

Same figure set as :mod:`viz_ppda_d`, but the per-draw B/P/H/E parameters now
come from the SensorSim simulator agent (Stages 1-7, see :mod:`run_agent`)
instead of the built-in scalar sampler. Each domain-randomization draw uses a
distinct *finalized* LLM candidate, mapped onto the dataset's topology by
:func:`adapter.agent_params_to_generator`.

Figures (under ``ppda/figures_llm/``):
* ``fig_signals_<dataset>.png``     — multi-IMU acc/gyro for one LLM param set.
* ``fig_domainrand_<dataset>.png``  — one IMU across N LLM param sets on the
  SAME real PPDA motion clip (shows LLM-driven augmentation diversity).

Run (after run_agent has produced agent_runs/latest.json):
    cd engines/wimusim
    PYTHONPATH=<repo_root> python -m ppda.viz_ppda_llm
"""
from __future__ import annotations

import json
import os
import time
from pathlib import Path

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt
import numpy as np

from .adapter import agent_params_to_generator
from .clips import representative
from .generator import WIMUSimPPDAEngine
from .index import Segment

# Per-dataset params (latest_<ds>.json). PPDA_PARAMS forces one explicit file.
_PARAM_DIRS = [
    Path(os.environ.get("PPDA_PARAMS_DIR", "/tmp/ppda_agent_runs")),
    Path(__file__).resolve().parent / "agent_runs",
]
_PARAM_OVERRIDE = os.environ.get("PPDA_PARAMS")

FIG_DIR = Path(__file__).resolve().parent / "figures_llm"
FIG_DIR_FALLBACK = Path("/tmp/ppda_figures_llm")

REP_IMUS = {
    "realdisp": ["BACK", "RLA", "LLA", "RT"],
    "realworld": ["WST", "LUA", "LLA", "LSH"],
    "mmfit": ["SWR", "SWL"],
}
AXIS_COLORS = ["#d1495b", "#00798c", "#edae49"]
DRAW_COLORS = ["#2e4057", "#e07a5f", "#3d8361", "#8367c7", "#c74f6b"]

# Default arm segment length (|x| of R_SHOULDER__R_ELBOW) used as a phenotype
# proxy in legends when custom_B_overrides is present.
_ARM_DEFAULT = 0.27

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


def _load_llm_params(ds: str) -> dict | None:
    """Per-dataset params (latest_<ds>.json), falling back to legacy latest.json
    and an explicit PPDA_PARAMS override."""
    paths: list[Path] = []
    if _PARAM_OVERRIDE:
        paths.append(Path(_PARAM_OVERRIDE))
    for d in _PARAM_DIRS:
        paths.append(d / f"latest_{ds}.json")
    for d in _PARAM_DIRS:
        paths.append(d / "latest.json")
    for p in paths:
        try:
            if p.exists():
                return json.loads(p.read_text())
        except OSError:
            continue
    return None


def _phenotype_arm(mapped: dict) -> float | None:
    """Applied arm-segment length (|dominant comp| of R_SHOULDER__R_ELBOW).

    Reads the *mapped* params (what the generator actually applies), so it is
    None for non-realdisp datasets where custom_B_overrides is dropped."""
    cb = mapped.get("custom_B_overrides") or {}
    v = cb.get("R_SHOULDER__R_ELBOW")
    if isinstance(v, (list, tuple)) and v:
        return abs(float(max(v, key=abs)))
    return None


def _body_label(mapped: dict) -> str:
    arm = _phenotype_arm(mapped)
    return f"arm={arm:.2f}m" if arm is not None else f"scale={mapped['body_scale']:.2f}"


def _draw_label(d: int, mapped: dict, final_params: dict) -> str:
    strap = "loose" if mapped.get("loose_strap") else "ok"
    return (f"cand {final_params.get('_idx', d)}: {_body_label(mapped)}, "
            f"pσ={mapped['placement_perturbation_m']:.03f}m/"
            f"{mapped['placement_perturbation_deg']:.0f}°, strap={strap}")


def _window(seg: Segment, seconds: float, offset_s: float = 0.0) -> Segment:
    n = int(round(seconds * seg.sample_rate))
    off = int(round(offset_s * seg.sample_rate))
    start = seg.start + off
    end = min(start + n, seg.end)
    return Segment(seg.dataset, seg.member, seg.clip_id, seg.activity_id,
                   seg.label, start, end, seg.sample_rate)


def _select_draws(cands: list[dict], dataset: str, n: int) -> list[dict]:
    """Pick ``n`` LLM candidates that are maximally spread on the axis that
    actually varies the signal for THIS dataset.

    * realdisp   → body phenotype (applied arm length) is the headline lever.
    * realworld / mmfit → custom_B / loose_strap are dropped, so placement
      perturbation magnitude is the only per-draw diversity; spread on that.

    Candidates whose mapped params are identical for this dataset are de-duped
    first (the LLM pool can draw the same phenotype twice), then the deduped set
    is sorted on the ranking key and sampled at evenly-spaced positions so the
    endpoints (and hence the widest visible spread) are always included.
    """
    seen: set[str] = set()
    pool: list[dict] = []
    for c in cands:
        fp = dict(c["final_params"])
        fp["_idx"] = c["index"]
        mapped = agent_params_to_generator(fp, dataset)
        sig = json.dumps(
            {k: mapped[k] for k in ("body_scale", "loose_strap",
                                    "placement_perturbation_m",
                                    "placement_perturbation_deg")}
            | {"cb": sorted((mapped.get("custom_B_overrides") or {}).items())},
            sort_keys=True, default=str,
        )
        if sig in seen:
            continue
        seen.add(sig)
        pool.append({"fp": fp, "mapped": mapped})

    def rank_key(item: dict) -> float:
        m = item["mapped"]
        if dataset == "realdisp":
            arm = _phenotype_arm(m)
            if arm is not None:
                return arm
        # non-realdisp (or realdisp on body_scale path): placement magnitude
        return m["placement_perturbation_m"] * 100.0 + m["placement_perturbation_deg"]

    pool.sort(key=rank_key)
    if len(pool) <= n:
        return pool
    # Evenly-spaced indices including both endpoints.
    idxs = [round(i * (len(pool) - 1) / (n - 1)) for i in range(n)] if n > 1 else [0]
    return [pool[i] for i in idxs]


def _savefig(fig, name: str) -> Path:
    for base in (FIG_DIR, FIG_DIR_FALLBACK):
        base.mkdir(parents=True, exist_ok=True)
        out = base / name
        for attempt in range(3):
            try:
                fig.savefig(out, bbox_inches="tight")
                plt.close(fig)
                return out
            except OSError as exc:
                if attempt == 2:
                    print(f"  savefig to {base} failed ({exc}); trying fallback")
                    break
                time.sleep(0.8)
    plt.close(fig)
    raise OSError(f"could not save {name} to any location")


def plot_signals(eng, pp, seg: Segment, mapped: dict, fp: dict, name: str) -> None:
    res = eng.generate(pp, seg, seed=fp.get("_idx", 0), params=mapped)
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
            flat = np.concatenate(stacked)
            lo, hi = np.percentile(flat, [0.5, 99.5])
            pad = 0.15 * (hi - lo + 1e-6)
            ax.set_ylim(lo - pad, hi + pad)
            if r == 0:
                ax.set_title(sensor.upper(), fontsize=10, weight="bold")
            ax.set_ylabel(f"{imu}\n({unit})", fontsize=8)
            if r == nrow - 1:
                ax.set_xlabel("time (s)")
            if r == 0 and c == 1:
                ax.legend(ncol=3, fontsize=7, loc="upper right", frameon=False)
    fig.suptitle(
        f"WIMUSim (PPDA-D, LLM params) — {seg.dataset} · {seg.label} · "
        f"{seg.sample_rate:.0f} Hz · {seg.duration_s:.1f} s · {len(imus)} IMUs\n"
        f"LLM candidate {fp.get('_idx')}: {_body_label(mapped)}, "
        f"strap={'loose' if mapped.get('loose_strap') else 'ok'}",
        fontsize=10, weight="bold",
    )
    fig.tight_layout(rect=(0, 0, 1, 0.95))
    out = _savefig(fig, name)
    print(f"  saved {out}  ({nrow} IMUs, {seg.n_frames} frames)")


def plot_domain_randomization(eng, pp, seg: Segment, draws: list[dict], name: str) -> None:
    imu = REP_IMUS[seg.dataset][0]
    results = [eng.generate(pp, seg, seed=d["fp"].get("_idx", i), params=d["mapped"])
               for i, d in enumerate(draws)]
    t = results[0].time
    fig, axes = plt.subplots(3, 1, figsize=(10, 5.6), sharex=True)
    handles, labels = [], []
    for k, axis in enumerate("xyz"):
        ax = axes[k]
        stacked = []
        for d, (res, drw) in enumerate(zip(results, draws)):
            sig = res.signals[f"{imu}_acc_{axis}"]
            stacked.append(sig)
            line, = ax.plot(t, sig, color=DRAW_COLORS[d % len(DRAW_COLORS)], lw=0.8)
            if k == 0:
                handles.append(line)
                labels.append(_draw_label(d, drw["mapped"], drw["fp"]))
        flat = np.concatenate(stacked)
        lo, hi = np.percentile(flat, [0.5, 99.5])
        pad = 0.15 * (hi - lo + 1e-6)
        ax.set_ylim(lo - pad, hi + pad)
        ax.set_ylabel(f"acc {axis} (m/s$^2$)")
    axes[-1].set_xlabel("time (s)")
    fig.legend(handles, labels, loc="upper center", bbox_to_anchor=(0.5, 0.93),
               ncol=min(3, len(draws)), fontsize=7, frameon=False)
    fig.suptitle(
        f"Domain randomization (LLM params) — {seg.dataset} · {seg.label} · IMU {imu}\n"
        f"one PPDA motion clip → {len(draws)} LLM-sampled B/P/H/E variants",
        fontsize=11, weight="bold",
    )
    fig.tight_layout(rect=(0, 0, 1, 0.9))
    out = _savefig(fig, name)
    print(f"  saved {out}  ({len(draws)} LLM draws of IMU {imu})")


def main() -> None:
    eng = WIMUSimPPDAEngine(device="cpu")
    n_draws = int(os.environ.get("N_DRAWS", "3"))
    datasets = tuple(
        d.strip() for d in os.environ.get("GEN_DATASETS", "realdisp,realworld,mmfit").split(",")
        if d.strip()
    )
    for ds in datasets:
        print(f"[{ds}]")
        payload = _load_llm_params(ds)
        if payload is None:
            print(f"  skip {ds}: no params (run `python -m ppda.run_agent` first)")
            continue
        cands = payload.get("finalized_candidates", [])
        if not cands:
            print(f"  skip {ds}: no finalized candidates")
            continue
        print(f"  loaded {len(cands)} LLM candidates from run {payload.get('run_id')} "
              f"(source={cands[0].get('source')})")
        # SAME fixed clip the agent reviewed (shared selector).
        pp, seg, _meta = representative(ds)
        vseg = _window(seg, seconds=8.0)
        draws = _select_draws(cands, ds, n_draws)
        # signals: use the first distinct candidate for this dataset.
        plot_signals(eng, pp, vseg, draws[0]["mapped"], draws[0]["fp"],
                     f"fig_signals_{ds}.png")
        plot_domain_randomization(eng, pp, vseg, draws, f"fig_domainrand_{ds}.png")
    print(f"\nfigures in {FIG_DIR}  (fallback {FIG_DIR_FALLBACK})")


if __name__ == "__main__":
    main()
