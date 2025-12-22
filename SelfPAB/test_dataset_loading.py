#!/usr/bin/env python3
"""Test dataset loading with the fixed split CSV logic."""

import sys
import yaml

# Load config
with open('params/MonoSelfPAB_upstream/config.yml', 'r') as f:
    cfg_dict = yaml.safe_load(f)

# Convert to object with attribute access
class Config:
    def __init__(self, d):
        for k, v in d.items():
            if isinstance(v, dict):
                setattr(self, k, Config(v))
            else:
                setattr(self, k, v)

cfg = Config(cfg_dict)

# Import dataset
import src.datasets

# Test train dataset
print("=" * 60)
print("Testing TRAIN dataset...")
print("=" * 60)
train_ds = src.datasets.get_dataset(
    dataset_name=cfg.DATASET,
    dataset_args=cfg.DATASET_ARGS,
    root_dir=cfg.TRAIN_DATA,
    config_path=cfg.CONFIG_PATH,
    valid_mode=False,
    test_mode=False
)
print(f"Train dataset length: {len(train_ds)}")

# Test validation dataset
print("\n" + "=" * 60)
print("Testing VALIDATION dataset...")
print("=" * 60)
valid_ds = src.datasets.get_dataset(
    dataset_name=cfg.DATASET,
    dataset_args=cfg.DATASET_ARGS,
    root_dir=cfg.TRAIN_DATA,
    config_path=cfg.CONFIG_PATH,
    valid_mode=True
)
print(f"Validation dataset length: {len(valid_ds)}")

# Test test dataset
print("\n" + "=" * 60)
print("Testing TEST dataset...")
print("=" * 60)
test_ds = src.datasets.get_dataset(
    dataset_name=cfg.DATASET,
    dataset_args=cfg.DATASET_ARGS,
    root_dir=cfg.TRAIN_DATA,
    config_path=cfg.CONFIG_PATH,
    test_mode=True
)
print(f"Test dataset length: {len(test_ds)}")

# Verify counts
print("\n" + "=" * 60)
print("SUMMARY:")
print("=" * 60)
print(f"Train samples: {len(train_ds)}")
print(f"Val samples: {len(valid_ds)}")
print(f"Test samples: {len(test_ds)}")
print(f"Total: {len(train_ds) + len(valid_ds) + len(test_ds)}")

if len(valid_ds) == 0:
    print("\n❌ ERROR: Validation dataset is still empty!")
    sys.exit(1)
else:
    print("\n✅ SUCCESS: All datasets loaded correctly!")
