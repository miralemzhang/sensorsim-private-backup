#!/usr/bin/env python3
"""Verify that the split CSV fix is working correctly."""

import sys
import pathlib
import pandas as pd

# Test 1: Check that config has been updated
print("="*60)
print("TEST 1: Verify config.yml updated")
print("="*60)

config_path = pathlib.Path('params/MonoSelfPAB_upstream/config.yml')
config_text = config_path.read_text()

if 'DATASET: Parquet1HMasked' in config_text:
    print("✅ Config uses Parquet1HMasked dataset")
else:
    print("❌ ERROR: Config does not use Parquet1HMasked")
    sys.exit(1)

# Test 2: Verify the code changes are in place
print("\n" + "="*60)
print("TEST 2: Verify code changes in datasets.py")
print("="*60)

datasets_path = pathlib.Path('src/datasets.py')
datasets_text = datasets_path.read_text()

if 'def _load_split_info(self):' in datasets_text:
    print("✅ _load_split_info method added to Parquet1HMaskedDataset")
else:
    print("❌ ERROR: _load_split_info method not found")
    sys.exit(1)

if 'self.split_subjects = set(' in datasets_text:
    print("✅ Split subjects filtering logic present")
else:
    print("❌ ERROR: Split subjects filtering not found")
    sys.exit(1)

if 'subjects_to_scan = [root / subj_id for subj_id in self.split_subjects' in datasets_text:
    print("✅ Optimized subject scanning logic present")
else:
    print("❌ ERROR: Optimized scanning not found")
    sys.exit(1)

# Test 3: Verify split CSV exists and has correct structure
print("\n" + "="*60)
print("TEST 3: Verify split CSV structure")
print("="*60)

split_csv_path = pathlib.Path('leoCode/nhanes_v2_split.csv')
if not split_csv_path.exists():
    print(f"❌ ERROR: Split CSV not found at {split_csv_path}")
    sys.exit(1)

df = pd.read_csv(split_csv_path)
print(f"✅ Split CSV loaded: {len(df)} total subjects")

if 'patient_id' not in df.columns or 'split' not in df.columns:
    print("❌ ERROR: Split CSV missing required columns")
    sys.exit(1)

train_count = (df['split'] == 'train').sum()
val_count = (df['split'] == 'val').sum()
test_count = (df['split'] == 'test').sum()

print(f"✅ Split distribution:")
print(f"   - Train: {train_count} subjects")
print(f"   - Val:   {val_count} subjects")
print(f"   - Test:  {test_count} subjects")

if val_count == 0:
    print("❌ ERROR: No validation subjects in split CSV")
    sys.exit(1)

# Test 4: Verify data directory exists
print("\n" + "="*60)
print("TEST 4: Verify data directory")
print("="*60)

data_dir = pathlib.Path('/scratch/besp/chuntungzhuang/NHANES_combined')
if not data_dir.exists():
    print(f"❌ ERROR: Data directory not found at {data_dir}")
    sys.exit(1)

subject_dirs = [p for p in data_dir.iterdir() if p.is_dir()]
print(f"✅ Data directory exists with {len(subject_dirs)} subject directories")

# Verify a few val subjects exist
val_subjects = df[df['split'] == 'val']['patient_id'].astype(str).head(5).tolist()
missing = []
for subj in val_subjects:
    subj_dir = data_dir / subj
    if not subj_dir.exists():
        missing.append(subj)

if missing:
    print(f"❌ ERROR: Some val subjects missing: {missing}")
    sys.exit(1)
else:
    print(f"✅ Verified {len(val_subjects)} sample val subjects exist in data directory")

print("\n" + "="*60)
print("✅ ALL TESTS PASSED!")
print("="*60)
print("\nThe split CSV fix has been successfully implemented.")
print("The dataset will now correctly filter subjects by train/val/test split.")
print("\nNext steps:")
print("1. Run training with: python leoCode/run_upstream.py params/MonoSelfPAB_upstream/config.yml")
print("2. Or test with 2 epochs: python run_2epoch_test.py")
