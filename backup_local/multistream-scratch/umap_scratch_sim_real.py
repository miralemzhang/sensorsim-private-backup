#!/usr/bin/env python
"""Sim-vs-real distribution-gap t-SNE for the from-scratch multi-stream models.

For a fixed (model, rf=0.5, sr=2.0, v1/seed0) we project the SAME real-test (o)
and held-out sim-val (x) samples through FIVE finetuned encoders:
  real_only | real+sim(none) | +CORAL10 | +CORAL100 | +DANN1
into one figure with five t-SNE sub-panels (color=class, marker=domain), so we
can literally see whether joint training / domain alignment pulls same-activity
sim into the real manifold. Also prints per-class centroid-gap / real-std and a
sim-vs-real logistic separability for each encoder (numbers > pictures).

sim-val is drawn from the SAME joint pool (PPDA + HumanML3D) the model trained
on, align=off (no rotation) to match the aloff runs.
"""
import argparse, glob, json, os, sys
from pathlib import Path
import numpy as np, torch
import matplotlib; matplotlib.use("Agg"); import matplotlib.pyplot as plt
from sklearn.manifold import TSNE
from sklearn.linear_model import LogisticRegression
from sklearn.model_selection import cross_val_score

REPO = "/projects/besp/miralemzhang/SensorSim-multistream"
SCRATCH_PKG = "/work/hdd/bgbj/miralemzhang/multistream-scratch"
sys.path.insert(0, REPO)
sys.path.insert(0, SCRATCH_PKG)
from ts_ssl.eval.multistream_datasets import (
    build_multistream_loaders, DATASET_SPECS, _load_real_split,
    _build_sim_sources, _combined_sim_pool, _load_sim_multi,
)
from ts_ssl_scratch import EarlyFusionScratchClassifier, build_scratch_encoder
import random as _random

ROOTS = {
    "v1": ("/work/hdd/bgbj/miralemzhang/multistream_scratch_out/phase1", "scr_"),
    "v2": ("/work/hdd/bgbj/miralemzhang/multistream_scratch_out/phase1_randreal", "rr_scr_"),
}
DEST = "/work/hdd/bgbj/miralemzhang/multistream_scratch_out/umap_figs"
os.makedirs(DEST, exist_ok=True)

# (label, subdir suffix) in panel order
ENCODERS = [
    ("real_only",       "realonly_f0.5"),
    ("real+sim (none)", "mix_r0.5_s2.0_none_aloff"),
    ("+CORAL \u03bb10",  "mix_r0.5_s2.0_coral10_aloff"),
    ("+CORAL \u03bb100", "mix_r0.5_s2.0_coral100_aloff"),
    ("+DANN \u03bb1",    "mix_r0.5_s2.0_dann1_aloff"),
]


def load_scratch_model(ckpt_path, device="cpu"):
    try:
        ck = torch.load(ckpt_path, map_location="cpu", weights_only=False)
    except TypeError:
        ck = torch.load(ckpt_path, map_location="cpu")
    cfg = ck["resolved_config"]
    mcfg = cfg.get("multistream", {}) or {}
    scfg = mcfg.get("scratch", {}) or {}
    model_name = scfg.get("model")
    params = scfg.get("params")
    ec = int(mcfg.get("channels", 3))
    es = int(mcfg.get("sampling_rate", 20)) * int(mcfg.get("window_sec", 10))
    names = ck["stream_names"]; ncls = int(ck["num_classes"])
    enc = build_scratch_encoder(str(model_name), ec * len(names), es, params)
    model = EarlyFusionScratchClassifier(enc, names, ncls,
                                         expected_channels=ec, expected_samples=es).to(device)
    dummy = torch.zeros(1, len(names), ec, es, device=device)
    model.initialize_head(dummy)
    model.load_state_dict(ck["model_state_dict"], strict=True)
    model.eval()
    return model, ck, cfg


def collect_real_test(loader, per_class, nclass):
    xs, ys, cnt = [], [], {c: 0 for c in range(nclass)}
    for xb, yb in loader:
        for i in range(len(yb)):
            c = int(yb[i])
            if cnt[c] < per_class:
                xs.append(xb[i]); ys.append(c); cnt[c] += 1
        if all(v >= per_class for v in cnt.values()):
            break
    return torch.stack(xs), np.array(ys)


def load_sim_val(spec, sources, accel_unit, per_class, nclass, seed):
    pool = _combined_sim_pool(spec, sources, "val")  # [(src, idx, cls)]
    by_c = {c: [] for c in range(nclass)}
    for (s, idx, cls) in pool:
        by_c[cls].append((s, idx, cls))
    rng = _random.Random(seed)
    chosen = []
    for c in range(nclass):
        items = by_c[c]; rng.shuffle(items)
        chosen.extend(items[:per_class])
    x, y = _load_sim_multi(spec, sources, chosen, accel_unit)
    return x, y.numpy()


@torch.no_grad()
def encode(model, x, bs=256):
    model.eval(); out = []
    for i in range(0, len(x), bs):
        out.append(model.encode_fused(x[i:i+bs].float()).cpu().numpy())
    return np.concatenate(out)


def gap_metrics(Z, y, src, nclass, names):
    rows = []
    for c in range(nclass):
        r = Z[(y == c) & (src == 0)]; s = Z[(y == c) & (src == 1)]
        if len(r) < 5 or len(s) < 5:
            continue
        gap = np.linalg.norm(r.mean(0) - s.mean(0))
        spread = np.sqrt(((r - r.mean(0)) ** 2).sum(1).mean())
        Xc = np.vstack([r, s]); yc = np.r_[np.zeros(len(r)), np.ones(len(s))]
        sep = cross_val_score(LogisticRegression(max_iter=2000), Xc, yc, cv=3).mean()
        rows.append((names[c], gap / max(spread, 1e-9), sep))
    return rows


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--dataset", required=True)
    ap.add_argument("--model", required=True)
    ap.add_argument("--seed", type=int, default=0)
    ap.add_argument("--per-class", type=int, default=300)
    ap.add_argument("--version", default="v1", choices=["v1", "v2"])
    args = ap.parse_args()
    P1, PFX = ROOTS[args.version]

    spec = DATASET_SPECS[args.dataset]
    # real loaders (mode real_only) just for class names + test loader
    base = build_multistream_loaders({"multistream": {"dataset": {
        "name": args.dataset, "seed": args.seed, "batch_size": 128,
        "num_workers": 2, "mode": "real_only"}}})
    names = list(base["class_names"]); nclass = int(base["num_classes"])
    per_class = args.per_class
    xr, yr = collect_real_test(base["test"], per_class, nclass)

    # sim sources from one checkpoint's resolved_config (joint PPDA+HML, aloff)
    d0 = f"{P1}/{PFX}{args.dataset}_{args.model}_{ENCODERS[1][1]}_s{args.seed}"
    _, _, cfg0 = load_scratch_model(f"{d0}/best_joint_model.pt")
    dc0 = cfg0["multistream"]["dataset"]
    accel_unit = str(dc0.get("accel_unit", "g")).lower()
    sources = _build_sim_sources(dc0, spec)
    xs, ys = load_sim_val(spec, sources, accel_unit, per_class, nclass, args.seed)
    print(f"[data] {args.dataset}/{args.model} real-test N={len(yr)} sim-val N={len(ys)} "
          f"nclass={nclass} n_src={len(sources)}", flush=True)

    n = len(ENCODERS)
    fig, axes = plt.subplots(1, n, figsize=(4.2 * n, 4.6))
    cmap = plt.cm.tab10(np.linspace(0, 1, max(nclass, 10)))
    summary = {}
    for ax, (label, sub) in zip(axes, ENCODERS):
        ckdir = f"{P1}/{PFX}{args.dataset}_{args.model}_{sub}_s{args.seed}"
        model, _, _ = load_scratch_model(f"{ckdir}/best_joint_model.pt")
        Zr = encode(model, xr); Zs = encode(model, xs)
        Z = np.vstack([Zr, Zs]); y = np.r_[yr, ys]
        src = np.r_[np.zeros(len(yr)), np.ones(len(ys))]
        rows = gap_metrics(Z, y, src, nclass, names)
        if rows:
            summary[label] = (float(np.mean([r[1] for r in rows])),
                              float(np.mean([r[2] for r in rows])))
        emb = TSNE(n_components=2, init="pca", perplexity=30, random_state=0).fit_transform(Z)
        for c in range(nclass):
            mr = (y == c) & (src == 0); ms = (y == c) & (src == 1)
            ax.scatter(emb[mr, 0], emb[mr, 1], s=10, color=cmap[c], marker="o", alpha=0.55)
            ax.scatter(emb[ms, 0], emb[ms, 1], s=16, color=cmap[c], marker="x", alpha=0.85)
        sub_t = ""
        if label in summary:
            sub_t = f"\nsep={summary[label][1]:.2f}  gap/std={summary[label][0]:.2f}"
        ax.set_title(f"{label}{sub_t}", fontsize=10)
        ax.set_xticks([]); ax.set_yticks([])
    # one shared legend (class colors) + marker key
    handles = [plt.Line2D([0], [0], marker="o", color="w", markerfacecolor=cmap[c],
                          markersize=7, label=names[c]) for c in range(nclass)]
    handles += [plt.Line2D([0], [0], marker="o", color="k", markerfacecolor="k",
                           markersize=7, label="o = real[test]", linestyle=""),
                plt.Line2D([0], [0], marker="x", color="k", markersize=7,
                           label="x = sim[val]", linestyle="")]
    fig.legend(handles=handles, ncol=min(nclass + 2, 8), fontsize=8,
               loc="lower center", bbox_to_anchor=(0.5, -0.02))
    fig.suptitle(f"{args.dataset} / {args.model} (rf=0.5, sr=2.0, {args.version}, seed{args.seed}) "
                 f"— sim(x) vs real(o) t-SNE across encoders", fontsize=12)
    fig.tight_layout(rect=[0, 0.06, 1, 0.96])
    out = f"{DEST}/tsne_{args.dataset}_{args.model}_rf0.5_sr2.0_{args.version}_s{args.seed}.png"
    fig.savefig(out, dpi=150, bbox_inches="tight"); plt.close(fig)
    print(f"[fig] {out}")
    print("[summary] encoder -> (mean centroidGap/realStd, mean sim-vs-real sep acc)")
    for k, v in summary.items():
        print(f"   {k:16s} gap/std={v[0]:.3f}  sep={v[1]:.3f}")


if __name__ == "__main__":
    main()
