from __future__ import annotations

from typing import Any, Dict

import torch
import pytorch_lightning as pl

from ts_ssl.eval.baseline_models import ResNet1DEncoder


class CNNModule(pl.LightningModule):
    """CNN baseline encoder module.

    This is intended for downstream/eval scripts that only require `encode(x)`.
    It is not a self-supervised pretraining method.
    """

    def __init__(self, cfg: Dict[str, Any]):
        super().__init__()
        self.cfg = cfg

        dcfg = cfg.get("data", {}) or {}
        mcfg = (cfg.get("method", {}) or {}).get("params", {}) or {}

        axes = int(dcfg.get("channels", dcfg.get("axes", 3)))

        emb_dim = int(mcfg.get("emb_dim", 256))
        base_channels = int(mcfg.get("base_channels", 64))
        layers = mcfg.get("layers", [2, 2, 2])
        layers_t = tuple(int(x) for x in layers)

        self.encoder = ResNet1DEncoder(
            in_channels=axes,
            base_channels=base_channels,
            layers=layers_t,
            emb_dim=emb_dim,
        )

    def encode(self, x: torch.Tensor) -> torch.Tensor:
        return self.encoder(x)

    def forward(self, x: torch.Tensor) -> torch.Tensor:
        return self.encode(x)

    def training_step(self, *args, **kwargs):  # pragma: no cover
        raise NotImplementedError(
            "Method 'cnn' is a supervised baseline encoder and is not supported for self-supervised pretraining."
        )

    def configure_optimizers(self):  # pragma: no cover
        return torch.optim.AdamW(self.parameters(), lr=1e-3)
