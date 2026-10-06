# HumanML3D IMU-text retrieval

This package implements the approved IMU2CLIP-style protocol documented in
[`PROTOCOL.md`](PROTOCOL.md). It does not reuse the old HML ST-GCN checkpoint,
classification head, optimizer, or text augmentation.

## Verified data artifacts

- 30-draw training data:
  `/work/nvme/besp/miralemzhang/hml3d_data_hml22`
- Compact valid-train index:
  `/work/nvme/besp/miralemzhang/hml3d_data_hml22/retrieval_train_index.json`
- Identity validation/test:
  `/work/nvme/besp/miralemzhang/hml3d_identity/{val,test}`
- Frozen CLIP text cache:
  `/work/nvme/besp/miralemzhang/hml3d_clip_vitb32_text`

## Main entry points

```bash
# Core model/loss/evaluator tests
python -m unittest hml_retrieval.tests.test_core -v

# Two-GPU training (the base file contains the approved full hyperparameters)
torchrun --standalone --nproc_per_node=2 -m hml_retrieval.train \
  --config hml_retrieval/configs/base.yaml \
  --backbone tinyhar --modality acc \
  --output-dir hml_retrieval_out/tinyhar_acc_seed1234

# Full identity-test retrieval
python -m hml_retrieval.evaluate \
  --checkpoint hml_retrieval_out/tinyhar_acc_seed1234/best_val_loss.pt \
  --backbone tinyhar --modality acc --split test \
  --output hml_retrieval_out/tinyhar_acc_seed1234/test.json
```

The full ten-run submission is intentionally not launched by any setup or
smoke script. It requires an explicit confirmation after smoke review.
