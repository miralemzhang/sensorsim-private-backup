from __future__ import annotations

from typing import Any, Dict

import torch
import pytorch_lightning as pl

from ts_ssl.eval.baseline_models import ViT1DEncoder


class ViTModule(pl.LightningModule):
    """ViT baseline encoder module.

    This is intended for downstream/eval scripts that only require `encode(x)`.
    It is not a self-supervised pretraining method.
    """

    def __init__(self, cfg: Dict[str, Any]):
        super().__init__()
        self.cfg = cfg

        dcfg = cfg.get("data", {}) or {}
        mcfg = (cfg.get("method", {}) or {}).get("params", {}) or {}

        axes = int(dcfg.get("channels", dcfg.get("axes", 3)))
        window_sec = int(dcfg.get("window_sec", 30))
        hz = float(dcfg.get("hz", 20))
        seq_len = int(round(window_sec * hz))

        self.encoder = ViT1DEncoder(
            in_channels=axes,
            seq_len=seq_len,
            patch_size=int(mcfg.get("patch_size", 10)),
            embed_dim=int(mcfg.get("embed_dim", 192)),
            depth=int(mcfg.get("depth", 12)),
            num_heads=int(mcfg.get("num_heads", 3)),
            mlp_ratio=float(mcfg.get("mlp_ratio", 4.0)),
            drop_rate=float(mcfg.get("drop_rate", 0.0)),
            attn_drop_rate=float(mcfg.get("attn_drop_rate", 0.0)),
            lead_wise=int(mcfg.get("lead_wise", 0)),
            patch_size_ch=int(mcfg.get("patch_size_ch", 1)),
            out_dim=int(mcfg.get("out_dim", 256)),
        )

    def encode(self, x: torch.Tensor) -> torch.Tensor:
        return self.encoder(x)

    def forward(self, x: torch.Tensor) -> torch.Tensor:
        return self.encode(x)

    def training_step(self, *args, **kwargs):  # pragma: no cover
        raise NotImplementedError(
            "Method 'vit' is a supervised baseline encoder and is not supported for self-supervised pretraining."
        )

    def configure_optimizers(self):  # pragma: no cover
        return torch.optim.AdamW(self.parameters(), lr=1e-3)
