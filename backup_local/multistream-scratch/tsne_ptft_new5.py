#!/usr/bin/env python
"""Per-dataset t-SNE of REAL-TEST embeddings: real_only(scratch) vs sim-pretrain->ft,
across k in {1,2,5,10,20,full}. One figure per dataset; 2 rows x 6 cols:
  row0 = real_only@k (from scratch) ; row1 = sim->ft@k (sim-pretrain init, r200)
Points colored by TRUE class. Each subpanel titled with the run's test f1_macro
(the linear head sits on this fused embedding, so f1 ~= embedding separability).

Goal: visualize WHY sim helps few-shot — sim-pretrained backbone should give more
class-separable real-test embeddings at small k, converging to scratch at k=full.
"""
import argparse, csv, os, sys
import numpy as np, torch
import matplotlib; matplotlib.use("Agg"); import matplotlib.pyplot as plt
from sklearn.manifold import TSNE

REPO = "/projects/besp/miralemzhang/SensorSim-multistream"
SCRATCH_PKG = "/work/hdd/bgbj/miralemzhang/multistream-scratch"
sys.path.insert(0, REPO); sys.path.insert(0, SCRATCH_PKG)
from ts_ssl.eval.multistream_datasets import build_multistream_loaders, DATASET_SPECS
from ts_ssl_scratch import EarlyFusionScratchClassifier, build_scratch_encoder

OUT = "/work/hdd/bgbj/miralemzhang/multistream_scratch_out/ptft_new5"
DEST = "/work/hdd/bgbj/miralemzhang/multistream_scratch_out/ptft_new5_tsne"
AGG = "/work/hdd/bgbj/miralemzhang/multistream_scratch_out/ptft_new5_figs/ptft_new5_agg.csv"
os.makedirs(DEST, exist_ok=True)
DSS = ["ucihar", "realworld", "shoaib", "har70plus", "whar"]
WEAK = {"whar", "har70plus"}
KS = ["1", "2", "5", "10", "20", "full"]
DEV = "cuda" if torch.cuda.is_available() else "cpu"


def load_f1_table():
    """(kind,ds,model,rp,k)->f1_macro mean, for subpanel annotation."""
    t = {}
    if not os.path.isfile(AGG):
        return t
    for r in csv.DictReader(open(AGG)):
        if r["metric"] != "f1_macro":
            continue
        t[(r["kind"], r["dataset"], r["model"], r["sim_ratio"], r["kshot"])] = float(r["mean"])
    return t


def load_scratch_model(ckpt_path):
    try:
        ck = torch.load(ckpt_path, map_location="cpu", weights_only=False)
    except TypeError:
        ck = torch.load(ckpt_path, map_location="cpu")
    cfg = ck["resolved_config"]; mcfg = cfg.get("multistream", {}) or {}
    scfg = mcfg.get("scratch", {}) or {}
    ec = int(mcfg.get("channels", 3)); es = int(mcfg.get("sampling_rate", 20)) * int(mcfg.get("window_sec", 10))
    names = ck["stream_names"]; ncls = int(ck["num_classes"])
    enc = build_scratch_encoder(str(scfg.get("model")), ec * len(names), es, scfg.get("params"))
    model = EarlyFusionScratchClassifier(enc, names, ncls, expected_channels=ec, expected_samples=es).to(DEV)
    model.initialize_head(torch.zeros(1, len(names), ec, es, device=DEV))
    model.load_state_dict(ck["model_state_dict"], strict=True); model.eval()
    return model


def collect_real_test(loader, per_class, nclass):
    xs, ys, cnt = [], [], {c: 0 for c in range(nclass)}
    for xb, yb in loader:
        for i in range(len(yb)):
            c = int(yb[i])
            if cnt[c] < per_class:
                xs.append(xb[i]); ys.append(c); cnt[c] += 1
    return torch.stack(xs), np.array(ys)


@torch.no_grad()
def encode(model, x, bs=256):
    out = []
    for i in range(0, len(x), bs):
        out.append(model.encode_fused(x[i:i+bs].float().to(DEV)).cpu().numpy())
    return np.concatenate(out)


def tsne2d(Z):
    n = len(Z)
    perp = max(5, min(30, (n - 1) // 3))
    return TSNE(n_components=2, init="pca", perplexity=perp, random_state=0).fit_transform(Z)


def plot_dataset(ds, model_name, per_class, ratio, f1t):
    spec = DATASET_SPECS[ds]
    base = build_multistream_loaders({"multistream": {"dataset": {
        "name": ds, "seed": 0, "batch_size": 128, "num_workers": 2, "mode": "real_only"}}})
    names = list(base["class_names"]); nclass = int(base["num_classes"])
    xr, yr = collect_real_test(base["test"], per_class, nclass)
    present = sorted(set(int(c) for c in yr))
    print(f"[{ds}/{model_name}] real-test pts={len(yr)} classes_present={present}", flush=True)
    cmap = plt.cm.tab10(np.linspace(0, 1, max(nclass, 10)))

    fig, axes = plt.subplots(2, len(KS), figsize=(3.1 * len(KS), 6.4))
    rows = [("real_only (scratch)", "ro"), (f"sim->ft (r{ratio})", "ft")]
    for ri, (rlab, kind) in enumerate(rows):
        for ci, k in enumerate(KS):
            ax = axes[ri, ci]
            if kind == "ro":
                ck = f"{OUT}/ro_{ds}_{model_name}_k{k}_s0/best_joint_model.pt"
                f1 = f1t.get(("ro", ds, model_name, "", k), float("nan"))
            else:
                ck = f"{OUT}/ft_{ds}_{model_name}_r{ratio}_k{k}_fullft_s0/best_joint_model.pt"
                f1 = f1t.get(("ft", ds, model_name, str(ratio), k), float("nan"))
            model = load_scratch_model(ck)
            Z = encode(model, xr)
            emb = tsne2d(Z)
            for c in present:
                m = (yr == c)
                ax.scatter(emb[m, 0], emb[m, 1], s=9, color=cmap[c], alpha=0.6, linewidths=0)
            ax.set_xticks([]); ax.set_yticks([])
            ax.set_title(f"k={k}  f1={f1:.2f}", fontsize=9)
            if ci == 0:
                ax.set_ylabel(rlab, fontsize=10)
            del model
            if DEV == "cuda":
                torch.cuda.empty_cache()
    handles = [plt.Line2D([0], [0], marker="o", color="w", markerfacecolor=cmap[c],
                          markersize=7, label=names[c]) for c in present]
    fig.legend(handles=handles, ncol=min(len(present), 8), fontsize=8,
               loc="lower center", bbox_to_anchor=(0.5, -0.02))
    tag = "  [WEAK TEST — caveat]" if ds in WEAK else ""
    fig.suptitle(f"{ds} / {model_name} — real-test t-SNE (color=class): real_only vs sim->ft{tag}",
                 fontsize=13, y=1.0)
    fig.tight_layout(rect=[0, 0.05, 1, 0.97])
    p = f"{DEST}/tsne_{ds}_{model_name}.png"
    fig.savefig(p, dpi=140, bbox_inches="tight"); plt.close(fig)
    print(f"[fig] {p}", flush=True)
    return p


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--model", default="deepconvlstm")
    ap.add_argument("--per-class", type=int, default=200)
    ap.add_argument("--ratio", default="200")
    ap.add_argument("--datasets", nargs="*", default=DSS)
    args = ap.parse_args()
    f1t = load_f1_table()
    print(f"device={DEV} model={args.model} ratio={args.ratio} per_class={args.per_class}")
    for ds in args.datasets:
        plot_dataset(ds, args.model, args.per_class, args.ratio, f1t)
    print("[tsne] done.")


if __name__ == "__main__":
    main()
