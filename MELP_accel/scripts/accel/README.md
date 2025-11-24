# Accelerometer Pretraining Bundle

Use `build_bundle.py` to copy the minimal source files required to run the
accelerometer contrastive pretraining loop and export embeddings into a clean
folder.

```bash
python scripts/accel/build_bundle.py --dest ./accel_bundle --manifest ./accel_bundle_manifest.txt
```

The resulting directory contains:
- Training entrypoint `scripts/accel/pretrain.py`
- Embedding exporter `scripts/accel/export_embeddings.py`
- Core accelerometer dataset/datamodule implementations with manifest support
- ECG-FM encoder plus supporting utilities (open-CLIP loss, attentional pooler)

### Hooking up your data

You can either keep the original `train/val/test` folder layout or supply a
single CSV manifest containing at least `filepath`, `patient_id`, and `split`
columns. For relative paths set `--relative-paths` and point `--data-root` (or
`--root` during export) to the directory that should prefix each entry.

Example manifest preview:

| filepath              | patient_id | split |
|-----------------------|------------|-------|
| subject1/hr_0001.parq | 1001       | train |
| subject1/hr_0002.parq | 1001       | train |
| subject2/hr_0101.parq | 2002       | val   |

### Pretraining

```bash
python scripts/accel/pretrain.py \
  --manifest /data/manifests/accel_manifest.csv \
  --data-root /data/accel_hourly \  # optional when manifest uses relative paths
  --fs-in 20 --fs-target 20 \       # keep native sampling
  --win-seconds 30 --step-seconds 5 \
  --batch-size 128 --devices 4
```

Optional flags:
- `--freeze-encoder` or `--freeze-encoder-layers N` for linear-probe style runs
- `--unfreeze-after-epochs N` to thaw frozen parameters mid-training

### Embedding export

```bash
python scripts/accel/export_embeddings.py \
  --manifest /data/manifests/accel_manifest.csv \
  --split val \
  --checkpoint /path/to/ckpt.ckpt \
  --output ./accel_embeddings_val.npy
```

Install the dependencies listed in `requirements.txt` (PyTorch, Lightning,
pandas, numpy, einops, timm, fairseq-signals, etc.) before running these steps.
