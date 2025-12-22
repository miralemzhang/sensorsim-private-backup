#!/usr/bin/env python3
"""Quick test to verify dataset loading works."""

import sys
sys.path.insert(0, '/scratch/besp/chuntungzhuang/SelfPAB_2')

import src.config

# Load config
cfg = src.config.UpstreamConfig('params/MonoSelfPAB_upstream/config.yml')

print("Config loaded successfully")
print(f"Dataset: {cfg.DATASET}")
print(f"Data root: {cfg.TRAIN_DATA}")
print(f"Split CSV: {cfg.DATASET_ARGS.get('split_csv', 'NOT SET')}")

# Try loading datasets
import src.datasets

print("\n" + "="*60)
print("Loading VALIDATION dataset...")
print("="*60)
valid_ds = src.datasets.get_dataset(
    cfg.DATASET,
    cfg.DATASET_ARGS,
    cfg.TRAIN_DATA,
    cfg.CONFIG_PATH,
    valid_mode=True
)
print(f"✅ Validation dataset size: {len(valid_ds)}")

print("\n" + "="*60)
print("Loading TRAIN dataset...")
print("="*60)
train_ds = src.datasets.get_dataset(
    cfg.DATASET,
    cfg.DATASET_ARGS,
    cfg.TRAIN_DATA,
    cfg.CONFIG_PATH,
    valid_mode=False,
    test_mode=False
)
print(f"✅ Train dataset size: {len(train_ds)}")

print("\n" + "="*60)
print("SUMMARY")
print("="*60)
print(f"Train: {len(train_ds)} samples")
print(f"Valid: {len(valid_ds)} samples")

if len(valid_ds) > 0:
    print("\n✅ SUCCESS: Validation dataset loads correctly!")
else:
    print("\n❌ FAILURE: Validation dataset is empty!")
    sys.exit(1)
