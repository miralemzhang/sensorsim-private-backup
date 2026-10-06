"""Aggregate the tinyhar real-sim sweep into a trend table."""
import json
import os

ROOT = "/work/hdd/bgbj/miralemzhang/multistream_scratch_out/tinyhar_sweep"
ORDER = [
    "real100", "sim_only",
    "r100_s100", "r100_s200", "r100_s400",
    "r10_only", "r10_s100", "r10_s200", "r10_s400",
    "r20_only", "r20_s100", "r20_s200", "r20_s400",
    "r50_only", "r50_s100", "r50_s200", "r50_s400",
]

rows = []
for tag in ORDER:
    meta = os.path.join(ROOT, f"tinyhar_{tag}", "metadata.json")
    if not os.path.isfile(meta):
        rows.append((tag, None))
        continue
    with open(meta) as f:
        m = json.load(f)
    rows.append((tag, m))

hdr = f"{'config':14s} {'train':>7s} {'bAcc':>6s} {'mF1':>6s} {'AUROC':>6s} {'acc':>6s} {'ep':>4s}"
print(hdr)
print("-" * len(hdr))
for tag, m in rows:
    if m is None:
        print(f"{tag:14s} {'--- pending/failed ---'}")
        continue
    mt = m["metrics"]
    n_tr = m["split_sizes"]["train"]
    print(f"{tag:14s} {n_tr:7d} {mt['balanced_accuracy']:6.3f} {mt['f1_macro']:6.3f} "
          f"{mt['roc_auc']:6.3f} {mt['accuracy']:6.3f} {m['best_epoch']:4d}")
