# ts_ssl — Motion SSL Benchmark (refactor)

`ts_ssl` is a self-contained refactor of a time-series self-supervised learning (SSL) benchmark codebase. The goal is to compare multiple pretraining families fairly under a shared training/dataloading stack, while varying key experimental axes like window length, sampling rate, and number of channels.

Legacy folders remain in the repository for reference, but **`ts_ssl/` is the source of truth**.

## Key Design Points

- **Single entrypoint**: run all experiments via `python -m ts_ssl.run`
- **Single DataModule**: method-agnostic dataloading with canonical batch `x: [B, C, T]`
- **Config-driven**: YAML + dotlist overrides; supports multiple config files merged in order
- **Fair-comparison axes live in `data:`** (window, stride, target hz, axes)
- **Dims that can be inferred are NOT user-configurable**
- **Scalable dataset indexing**: avoids reading millions of files at startup by assuming fixed file duration
- **On-the-fly downsampling**: raw files at `native_hz` can be downsampled to target `hz` at load time
- **Parameter count logging + fairness caps**: optional enforcement to keep runs comparable

## Methods Currently Implemented

All methods use the same dataloading + Trainer plumbing; only the method module differs.

- `simclr` — contrastive (NT-Xent)
- `dino` — teacher–student + EMA, multi-crop
- `melp_contrastive` — contrastive slot under MELP name (ts_ssl-native)
- `patchtst` — masked patch reconstruction (PatchTST_Accel backbone)
- `selfpab` — spectrogram-based contrastive (spectrogram boundary inside backbone)
- `ar_gru` — autoregressive baseline (next-step prediction)

## Installation

From the repository root:

```bash
pip install -e .
```

This exposes the `ts_ssl` package for `python -m ts_ssl.run`.

### Optional Extras

If you want WandB logging:

```bash
pip install -e ".[wandb]"
```

## Data Format

The dataloader expects a directory of many short recordings (e.g. 10-minute segments). `data.data_root` can be a single root or multiple roots comma-separated.

Canonical batch is always:

```python
x: torch.Tensor with shape [B, C, T]  # C=channels, T=window_sec * hz
```

### File Extension

Default is `.parquet`:

```yaml
data:
  file_extension: .parquet
```

`data.parquet_columns` can be set to select columns.

### Fixed-Duration Fast Indexing (Recommended)

To scale to millions of files, enable fixed-duration indexing:

```yaml
data:
  assume_fixed_duration: true
  file_duration_sec: 600   # 10 minutes
```

This avoids scanning/parsing files at startup and computes window indices arithmetically.

### Downsampling (native_hz → hz)

Raw files are assumed sampled at `native_hz` (default 20Hz). You can specify a smaller target `hz` and the dataset will downsample each loaded window on the fly.

```yaml
data:
  native_hz: 20
  hz: 10
```

**Constraint**: `native_hz % hz == 0`

## Running Experiments

`ts_ssl.run` supports multiple YAML configs merged in order (later overrides earlier):

```bash
python -m ts_ssl.run \
  --config ts_ssl/config/default.yaml \
  --config ts_ssl/config/methods/simclr.yaml \
  --config ts_ssl/config/presets/medium.yaml
```

Override any setting via dotlist arguments at the end:

```bash
python -m ts_ssl.run \
  --config ts_ssl/config/default.yaml \
  --config ts_ssl/config/methods/dino.yaml \
  --config ts_ssl/config/presets/small.yaml \
  data.window_sec=30 data.hz=5 trainer.max_epochs=10
```

### Method Configs

Per-method config templates live in:

```
ts_ssl/config/methods/*.yaml
```

### Size Presets

Presets are namespaced under `preset:` to be composable. They are applied in a method-aware way (e.g. `preset.vit` for ViT-based methods, `preset.patchtst` for PatchTST).

```
ts_ssl/config/presets/small.yaml
ts_ssl/config/presets/medium.yaml
ts_ssl/config/presets/large.yaml
```

## Parameter Count and Fairness Caps

At startup, the runner prints:

- total params
- trainable params
- per-component breakdown

You can optionally enforce caps:

```yaml
fairness:
  max_total_params: 25000000
  max_trainable_params: 25000000
```

**Note**: DINO has a frozen teacher, so total params > trainable params by design.

## Checkpointing and Run Directories

The intended layout is:

```
outputs/<run_name>/
  checkpoints/
    best.ckpt
    last.ckpt
  logs/
```

`run_name` should be auto-derived from key experiment settings: method, preset, backbone size, window/hz/axes, seed, etc. WandB (if enabled) should default to using the same `run_name` and `run_dir`, unless overridden.

Checkpointing configuration lives in `checkpointing:` in the base config, and is wired in `build_trainer`.

## Tuning Presets

To see parameter counts across all method×preset combos:

```bash
python -m ts_ssl.scripts.tune_presets \
  --base ts_ssl/config/default.yaml \
  data.window_sec=60 data.hz=10
```

This prints a table of total/trainable params per configuration so you can tune preset values once and then lock them.