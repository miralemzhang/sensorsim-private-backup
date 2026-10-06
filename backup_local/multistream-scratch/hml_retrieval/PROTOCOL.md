# HML IMU2CLIP protocol

## Frozen reference

- Repository: `facebookresearch/imu2clip`
- Local read-only reference: `/work/hdd/bgbj/miralemzhang/imu2clip`
- `main` commit: `6353031682073c605982586ecf241a5087907593`
- Source configuration: `configs/train_contrastive/ego4d_imu2text_mw2.yaml`
- Source loss: `lib/loss.py`
- Source optimizer/checkpoint: `lib/train_modules.py`, `pretraining.py`

The source-code protocol is batch 32/GPU, eight-GPU local in-batch negatives,
Adam at `2e-4`, 15 epochs, no scheduler, learnable scalar temperature initialized
to `0.1`, and the sum of both InfoNCE directions. This differs from optimizer
details reported in the paper, so the paper recipe is not mixed into this run.

## Required HML adaptations

- Replace the official six-channel CNN-GRU with one of the five existing
  random-initialized early-fusion HAR backbones.
- Project each backbone's 128-D feature with `Linear(128, 512)`.
- Use 22 HumanML3D simulated sensor nodes, either acc-only (`Cin=66`) or
  acc+gyro (`Cin=132`), at 200 samples.
- Freeze OpenAI CLIP ViT-B/32 and use cached 512-D text embeddings.
- Train for the user-approved 100 epochs on two GPUs; retain official batch
  32/GPU and local-negative behavior.
- Use all equivalent mirror clips and exact duplicate captions as positives.
- Train on one deterministic random draw and caption per clip per epoch.
- Select by full-gallery duplicate-aware identity-val symmetric loss.

No HAR checkpoint, classifier head, PPDA text, old UniMTS optimizer,
cross-GPU embedding gather, scheduler, early stopping, gradient accumulation,
gradient clipping, or second CLIP logit scale is used.
