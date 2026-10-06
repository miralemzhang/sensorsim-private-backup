"""Full Phase-1 aggregation: v1 (stratified real few-shot) vs v2 (random real).

Scans both output roots, groups runs by (version, model, dataset, config) over the
3 seeds, and reports mean/std for balanced_accuracy, f1_macro, roc_auc, accuracy.
Writes a complete tidy CSV and prints a structured digest + a data-integrity report
(seed counts per cell, any missing/short cells).
"""
import json, glob, os, re, statistics as st, csv

ROOTS = {
    "v1": "/work/hdd/bgbj/miralemzhang/multistream_scratch_out/phase1",
    "v2": "/work/hdd/bgbj/miralemzhang/multistream_scratch_out/phase1_randreal",
}
MODELS = ["tinyhar", "attend", "deepconvlstm", "cnn1d", "transformer"]
DATASETS = ["opp_g", "mhealth"]
DAS = ["none", "coral10", "coral100", "dann1"]
METRICS = ["balanced_accuracy", "f1_macro", "roc_auc", "accuracy"]


def config_list():
    """The canonical 41 configs (order stable) per (model x dataset)."""
    cfgs = [f"realonly_f{rf}" for rf in ["1.0", "0.1", "0.2", "0.5"]]
    cfgs += ["simonly_aloff"]
    for rf in ["0.1", "0.2", "0.5"]:
        for sr in ["1.0", "2.0", "4.0"]:
            for da in DAS:
                cfgs.append(f"mix_r{rf}_s{sr}_{da}_aloff")
    return cfgs


CONFIGS = config_list()
assert len(CONFIGS) == 41, len(CONFIGS)


def parse(version, model, ds):
    """Return {config: [ {metric:val}, ... per seed ]} for one (version,model,ds)."""
    root = ROOTS[version]
    pfx = "rr_scr_" if version == "v2" else "scr_"
    out = {}
    for m in glob.glob(f"{root}/{pfx}{ds}_{model}_*/metadata.json"):
        tag = os.path.basename(os.path.dirname(m))
        key = re.sub(r"_s\d+$", "", tag).replace(f"{pfx}{ds}_{model}_", "")
        try:
            d = json.load(open(m))
        except Exception:
            continue
        mt = d.get("metrics", {}) or {}
        row = {k: mt.get(k) for k in METRICS}
        row["_train"] = (d.get("split_sizes", {}) or {}).get("train")
        out.setdefault(key, []).append(row)
    return out


def agg(rows, metric):
    xs = [r[metric] for r in rows if r.get(metric) is not None]
    if not xs:
        return None, None, 0
    return st.mean(xs), (st.pstdev(xs) if len(xs) > 1 else 0.0), len(xs)


# ---- build tidy records + integrity report ----
records = []          # tidy CSV rows
grand = {}            # grand[(version,model,ds,config)] = {metric:(mean,std,n)}
short = []            # cells with n<3
missing = []          # cells with no runs at all
for version in ["v1", "v2"]:
    for model in MODELS:
        for ds in DATASETS:
            data = parse(version, model, ds)
            for cfg in CONFIGS:
                rows = data.get(cfg, [])
                cell = {}
                for me in METRICS:
                    mean, sd, n = agg(rows, me)
                    cell[me] = (mean, sd, n)
                grand[(version, model, ds, cfg)] = cell
                nseed = cell["f1_macro"][2]
                if nseed == 0:
                    missing.append(f"{version}/{model}/{ds}/{cfg}")
                elif nseed < 3:
                    short.append(f"{version}/{model}/{ds}/{cfg} (n={nseed})")
                rec = {"version": version, "model": model, "dataset": ds, "config": cfg,
                       "n_seed": nseed}
                for me in METRICS:
                    mean, sd, n = cell[me]
                    rec[f"{me}_mean"] = f"{mean:.4f}" if mean is not None else ""
                    rec[f"{me}_std"] = f"{sd:.4f}" if sd is not None else ""
                records.append(rec)

csv_path = "/work/hdd/bgbj/miralemzhang/multistream_scratch_out/phase1_summary.csv"
with open(csv_path, "w", newline="") as f:
    w = csv.DictWriter(f, fieldnames=list(records[0].keys()))
    w.writeheader()
    w.writerows(records)

print("=" * 70)
print("DATA INTEGRITY")
print("=" * 70)
tot = len(MODELS) * len(DATASETS) * len(CONFIGS)
for version in ["v1", "v2"]:
    full = sum(1 for k, v in grand.items() if k[0] == version and v["f1_macro"][2] == 3)
    any_ = sum(1 for k, v in grand.items() if k[0] == version and v["f1_macro"][2] > 0)
    print(f"  {version}: cells with n=3: {full}/{tot} ; with >=1: {any_}/{tot}")
print(f"  MISSING cells (n=0): {len(missing)} -> {missing}")
print(f"  SHORT cells (n<3):   {len(short)} -> {short}")
print(f"  tidy CSV -> {csv_path}")


def gm(version, model, ds, cfg, me="f1_macro"):
    return grand[(version, model, ds, cfg)][me]


# ---- digest: per model x dataset, both versions ----
for model in MODELS:
    for ds in DATASETS:
        print("\n" + "=" * 70)
        print(f"{model} × {ds}   (macro-F1 mean±std; Δ = vs real_only@same frac)")
        print("=" * 70)
        for version in ["v1", "v2"]:
            ro = {rf: gm(version, model, ds, f"realonly_f{rf}")[0] for rf in ["1.0", "0.5", "0.2", "0.1"]}
            so = gm(version, model, ds, "simonly_aloff")
            def fx(x): return f"{x:.3f}" if x is not None else "  -- "
            head = "  ".join(f"f{rf}={fx(ro[rf])}" for rf in ["1.0", "0.5", "0.2", "0.1"])
            print(f"\n[{version}] real_only {head}   | sim_only={fx(so[0])}±{so[1]:.3f}(n{so[2]})")
            print(f"      {'cell':12s} | " + " | ".join(f"{da:>14s}" for da in DAS))
            for rf in ["0.1", "0.2", "0.5"]:
                base = ro[rf]
                for sr in ["1.0", "2.0", "4.0"]:
                    cells = []
                    for da in DAS:
                        mean, sd, n = gm(version, model, ds, f"mix_r{rf}_s{sr}_{da}_aloff")
                        if mean is None:
                            cells.append("      --      ")
                        else:
                            d = mean - base if base is not None else 0
                            mk = "" if n == 3 else f"~{n}"
                            cells.append(f"{mean:.3f}({d:+.3f}){mk}")
                    print(f"  r{rf} s{sr} b={fx(base)} | " + " | ".join(f"{c:>14s}" for c in cells))
