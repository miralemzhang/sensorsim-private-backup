# verify_dataset.py
import os, sys, torch
from collections.abc import Sequence

# ---- EDIT THESE IF NEEDED ----
CONFIG   = "/projects/bodymaps/Zhuang/ccvlWork/SelfPAB/params/MonoSelfPAB_upstream/config.yml"
DATA_ROOT= "/projects/bodymaps/Zhuang/ccvlWork/motionData"
# ------------------------------

sys.path.append(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, "/projects/bodymaps/Zhuang/ccvlWork/SelfPAB")
import src.config, src.datasets

def tree_shapes(obj):
    if torch.is_tensor(obj): return tuple(obj.shape)
    if isinstance(obj, dict): return {k: tree_shapes(v) for k, v in obj.items()}
    if isinstance(obj, Sequence): return [tree_shapes(x) for x in obj]
    return type(obj).__name__

def first_batch(dl):
    it = iter(dl)
    return next(it)

cfg = src.config.UpstreamConfig(CONFIG)
ds  = src.datasets.get_dataset(
    dataset_name=cfg.DATASET,
    dataset_args=cfg.DATASET_ARGS,
    root_dir=DATA_ROOT,
    config_path=cfg.CONFIG_PATH,
    test_mode=False, valid_mode=False
)

print("\n=== DATASET SUMMARY ===")
print("Class           :", type(ds).__name__)
print("Len (items)     :", len(ds))
print("seq_length (T)  :", ds.seq_length if hasattr(ds, 'seq_length') else 'n/a')
print("input_shape (F) :", ds.input_shape if hasattr(ds, 'input_shape') else 'n/a')
print("output_shapes   :", ds.output_shapes if hasattr(ds, 'output_shapes') else 'n/a')

# Normalization dir (created during the moments pass)
norm_dir = os.path.join(
    cfg.CONFIG_PATH,
    f"normalization_params_HUNT4_feats{ds.input_shape}_seqlen{ds.seq_length}"
)
print("\nNorm dir        :", norm_dir)
print("mean.csv exists :", os.path.exists(os.path.join(norm_dir, "mean.csv")))
print("std.csv exists  :", os.path.exists(os.path.join(norm_dir, "std.csv")))

collate = getattr(ds, "collate_fn", None)
dl = torch.utils.data.DataLoader(
    ds,
    batch_size=cfg.ALGORITHM_ARGS["batch_size"],
    shuffle=True,
    num_workers=cfg.NUM_WORKERS,
    collate_fn=collate
)

batch = first_batch(dl)
print("\n=== BATCH STRUCTURE ===")
print(tree_shapes(batch))

# Try to unpack common SelfPAB upstream shapes
x, y = batch
x_main = x[0] if isinstance(x, (list, tuple)) else x

clean = mask = None
if isinstance(y, (list, tuple)):
    pair = y[0] if isinstance(y[0], (list, tuple)) else y
    if isinstance(pair, (list, tuple)) and len(pair) >= 2 \
       and torch.is_tensor(pair[0]) and torch.is_tensor(pair[1]):
        clean, mask = pair[0], pair[1]
    elif torch.is_tensor(pair):
        clean = pair

print("\n=== UNPACKED TENSORS ===")
print("x_main:", None if x_main is None else x_main.shape)
print("clean :", None if clean is None else clean.shape)
print("mask  :", None if mask  is None else mask.shape)

# Sanity checks
if torch.is_tensor(x_main):
    B, T, F = x_main.shape
    assert F == ds.input_shape, f"Feature dim mismatch: {F} vs ds.input_shape={ds.input_shape}"
    if clean is not None: assert clean.shape == x_main.shape, "clean shape != x shape"
    if mask  is not None: assert  mask.shape == x_main.shape,  "mask shape != x shape"
    print("\nOK: feature dims and (optional) clean/mask align with the dataset config.")
else:
    print("\nNote: x_main is not a Tensor; inspect the batch structure above.")
