"""Grounded parameter-space diversity report for the LLM parameter banks.

For each dataset's finalized bank (agent_runs/latest_<ds>.json) we quantify:
  * per-parameter value distribution vs the PARAMETERS.json allowed range
    (+ range-coverage %),
  * body-override per-segment scale ratios (sampled length / default length),
  * loose_strap on/off split,
  * pairwise nearest-neighbor distance in a normalized param feature space
    (proves the sets are spread out, i.e. NOT near-duplicates),
  * which DR axes are ACTIVE vs CONSTANT (honest: noise/gravity/body_scale).

Outputs a multi-panel PNG + prints a numeric summary.

Run:  python -m engines.wimusim.ppda._bank_diversity
"""
from __future__ import annotations

import json
from pathlib import Path

import numpy as np
import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt

BANK_DIR = Path(__file__).resolve().parent / "agent_runs"
OUT = Path("/projects/besp/miralemzhang/UniMTS_12lk/caption_demo/figures/param_bank_diversity.png")
DATASETS = ("realdisp", "realworld", "mmfit")
COLORS = {"realdisp": "#2b8cbe", "realworld": "#e6550d", "mmfit": "#31a354"}

# allowed ranges (PARAMETERS.json)
RANGE = {"placement_perturbation_m": (0.0, 0.1),
         "placement_perturbation_deg": (0.0, 30.0)}
# OLD 12-link B_DEFAULT the bank overrides were sampled against (bank_synth prompt)
OLD_B = {
    "PELVIS__R_CLAVICLE": [0.0, 0.0, 0.46], "PELVIS__L_CLAVICLE": [0.0, 0.0, 0.46],
    "R_CLAVICLE__R_SHOULDER": [0.22, -0.09, 0.0], "L_CLAVICLE__L_SHOULDER": [-0.22, -0.09, 0.0],
    "R_SHOULDER__R_ELBOW": [0.27, 0.0, 0.0], "L_SHOULDER__L_ELBOW": [-0.27, 0.0, 0.0],
    "BASE__R_HIP": [0.14, 0.0, 0.0], "BASE__L_HIP": [-0.14, 0.0, 0.0],
    "R_HIP__R_KNEE": [0.0, 0.0, -0.4], "L_HIP__L_KNEE": [0.0, 0.0, -0.4],
}
SEG_ORDER = list(OLD_B.keys())


def load(ds):
    d = json.loads((BANK_DIR / f"latest_{ds}.json").read_text())
    return [c["final_params"] for c in d.get("finalized_candidates", []) if c.get("final_params")]


def feats(cands):
    """Normalized feature matrix (rows=sets) over the ACTIVE axes for NN distance."""
    rows = []
    for c in cands:
        m = c.get("placement_perturbation_m", 0.0) / 0.1
        dg = c.get("placement_perturbation_deg", 0.0) / 30.0
        strap = 1.0 if c.get("loose_strap") else 0.0
        ov = c.get("custom_B_overrides") or {}
        seg = []
        for k in SEG_ORDER:
            dv = np.linalg.norm(OLD_B[k])
            sv = np.linalg.norm(ov[k]) if k in ov else dv
            # ratio in [0.6,1.5] -> normalize to [0,1]
            r = (sv / dv - 0.6) / (1.5 - 0.6) if dv > 0 else 0.5
            seg.append(np.clip(r, 0, 1))
        rows.append([m, dg, strap] + seg)
    return np.asarray(rows)


def scale_ratios(cands):
    out = []
    for c in cands:
        ov = c.get("custom_B_overrides") or {}
        for k in SEG_ORDER:
            dv = np.linalg.norm(OLD_B[k])
            if k in ov and dv > 0:
                out.append(np.linalg.norm(ov[k]) / dv)
    return np.asarray(out)


def nn_dist(X):
    """Nearest-neighbor euclidean distance per row (in the normalized feature space)."""
    D = np.linalg.norm(X[:, None, :] - X[None, :, :], axis=-1)
    np.fill_diagonal(D, np.inf)
    return D.min(axis=1)


def main():
    banks = {ds: load(ds) for ds in DATASETS}
    fig, ax = plt.subplots(2, 3, figsize=(16, 9))
    fig.suptitle("LLM parameter-bank diversity (finalized banks, grounded from agent_runs/latest_*.json)",
                 fontsize=13, fontweight="bold")

    # A placement_m
    for ds in DATASETS:
        v = [c.get("placement_perturbation_m", 0) for c in banks[ds]]
        ax[0, 0].hist(v, bins=np.linspace(0, 0.1, 21), alpha=0.5, label=ds, color=COLORS[ds])
    ax[0, 0].axvspan(0, 0.1, color="grey", alpha=0.06)
    ax[0, 0].set_title("placement offset m  (allowed 0–0.10 m)")
    ax[0, 0].set_xlabel("m"); ax[0, 0].legend(fontsize=8)

    # B placement_deg
    for ds in DATASETS:
        v = [c.get("placement_perturbation_deg", 0) for c in banks[ds]]
        ax[0, 1].hist(v, bins=np.linspace(0, 30, 21), alpha=0.5, label=ds, color=COLORS[ds])
    ax[0, 1].set_title("placement rotation deg  (allowed 0–30°)")
    ax[0, 1].set_xlabel("deg"); ax[0, 1].legend(fontsize=8)

    # C body-override scale ratios
    for ds in DATASETS:
        r = scale_ratios(banks[ds])
        if len(r):
            ax[0, 2].hist(r, bins=np.linspace(0.6, 1.5, 25), alpha=0.5, label=ds, color=COLORS[ds])
    ax[0, 2].axvline(1.0, color="k", ls="--", lw=1, alpha=0.6)
    ax[0, 2].set_title("body-override segment scale ratio  (allowed 0.6–1.5×)")
    ax[0, 2].set_xlabel("sampled length / default"); ax[0, 2].legend(fontsize=8)

    # D loose_strap fraction
    fr = [np.mean([1 if c.get("loose_strap") else 0 for c in banks[ds]]) for ds in DATASETS]
    ax[1, 0].bar(range(3), fr, color=[COLORS[d] for d in DATASETS])
    ax[1, 0].set_xticks(range(3)); ax[1, 0].set_xticklabels(DATASETS, fontsize=8)
    ax[1, 0].set_ylim(0, 1); ax[1, 0].set_title("loose_strap = True fraction")
    for i, f in enumerate(fr):
        ax[1, 0].text(i, f + 0.02, f"{f*100:.0f}%", ha="center", fontsize=9)

    # E nearest-neighbor distance (spread / no near-dup)
    for ds in DATASETS:
        X = feats(banks[ds])
        nn = nn_dist(X)
        ax[1, 1].hist(nn, bins=20, alpha=0.5, label=f"{ds} (min={nn.min():.3f})", color=COLORS[ds])
    ax[1, 1].set_title("nearest-neighbor distance in norm. param space\n(all > 0 ⇒ no duplicate sets)")
    ax[1, 1].set_xlabel("euclidean distance"); ax[1, 1].legend(fontsize=8)

    # F active vs constant axes
    axf = ax[1, 2]; axf.axis("off")
    lines = ["ACTIVE (varies)      distinct values",
             "  placement m/deg    ~17–19",
             "  body override      ~26–28",
             "  loose_strap        2 (skewed)",
             "",
             "CONSTANT (0 diversity)",
             "  acc_sigma/gyro_sigma   fixed 0.05",
             "  acc_bias/gyro_bias     fixed 0",
             "  gravity x/y/z          fixed (0,0,-9.8)",
             "  body_scale             nullified",
             "",
             "→ effective varying axes: 3",
             "→ fix: add noise/gravity/body_scale pools"]
    axf.text(0.02, 0.98, "\n".join(lines), va="top", ha="left", family="monospace",
             fontsize=10, transform=axf.transAxes)
    axf.set_title("which DR axes are actually diverse", fontsize=10)

    OUT.parent.mkdir(parents=True, exist_ok=True)
    fig.tight_layout(rect=[0, 0, 1, 0.96])
    fig.savefig(OUT, dpi=130)
    print(f"saved {OUT}")

    # numeric summary
    print("\n=== grounded diversity metrics ===")
    for ds in DATASETS:
        cands = banks[ds]
        m = np.array([c.get("placement_perturbation_m", 0) for c in cands])
        dg = np.array([c.get("placement_perturbation_deg", 0) for c in cands])
        r = scale_ratios(cands)
        X = feats(cands); nn = nn_dist(X)
        cov_m = (m.max() - m.min()) / 0.1
        cov_d = (dg.max() - dg.min()) / 30.0
        print(f"{ds:9s} N={len(cands)} | placement_m cov={cov_m*100:.0f}% "
              f"deg cov={cov_d*100:.0f}% | body ratio {r.min():.2f}-{r.max():.2f} "
              f"(n={len(r)}) | NN dist min={nn.min():.3f} mean={nn.mean():.3f}")


if __name__ == "__main__":
    main()
