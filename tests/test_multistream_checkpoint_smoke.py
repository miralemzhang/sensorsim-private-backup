from __future__ import annotations

import os
from pathlib import Path

import pytest
import torch
import torch.nn as nn

from ts_ssl.eval.multistream_full_finetune import (
    MultiStreamEncoderClassifier,
    extract_finetune_encoder,
    load_pretrained_module,
)
from ts_ssl.run import apply_preset, load_configs


CHECKPOINT_ROOT = Path("/work/hdd/bgbj/motion_checkpoints")


@pytest.mark.checkpoint_smoke
@pytest.mark.parametrize(
    "method", ["simclr", "dino", "ar_transformer", "ar_gru", "patchtst", "relcon"]
)
def test_canonical_checkpoint_strict_load_10_second_step(method: str):
    if os.environ.get("RUN_CHECKPOINT_SMOKE") != "1":
        pytest.skip("set RUN_CHECKPOINT_SMOKE=1 to run canonical checkpoint smoke tests")
    checkpoint = CHECKPOINT_ROOT / method / "last.ckpt"
    if not checkpoint.is_file():
        pytest.skip(f"checkpoint is unavailable: {checkpoint}")
    root = Path(__file__).resolve().parents[1]
    cfg = load_configs(
        [
            str(root / "ts_ssl/config/default.yaml"),
            str(root / f"ts_ssl/config/methods/{method}.yaml"),
            str(root / "ts_ssl/config/presets/small.yaml"),
        ]
    )
    cfg = apply_preset(cfg)
    cfg["data"]["channels"] = 3
    cfg["data"]["axes"] = 3
    module = load_pretrained_module(cfg, checkpoint)
    encoder = extract_finetune_encoder(method, module)
    model = MultiStreamEncoderClassifier(encoder, ["wrist"], 2)
    x = torch.randn(2, 1, 3, 200)
    model.initialize_head(x)
    optimizer = torch.optim.AdamW(model.parameters(), lr=1e-4)
    loss = nn.CrossEntropyLoss()(model(x), torch.tensor([0, 1]))
    loss.backward()
    optimizer.step()
