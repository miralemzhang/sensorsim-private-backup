# ts_ssl (unified runner)

This folder provides a *single* entrypoint to run multiple SSL pretraining methods in this repository with a single YAML config.

## Run (SimCLR adapter currently wired)

```bash
python -m ts_ssl.run --config ts_ssl/config/default.yaml \
  data.data_root=/path/to/npy_or_pt_files \
  trainer.max_epochs=100 \
  logging.wandb.enabled=true logging.wandb.project=motion_ssl
```

Overrides use a simple dotlist format: `key.subkey=value`.

## Methods (planned)

- simclr ✅ (adapter uses existing `simclr_accel` code)
- dino (TODO)
- patchtst (TODO)
- selfpab (TODO)
- melp_contrastive (TODO)
- ar_gru (TODO)  # NOTE: AR-GRU is considered a separate family/method from contrastive.
