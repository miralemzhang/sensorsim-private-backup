from __future__ import annotations

from typing import Any, Dict

import pytorch_lightning as pl
import torch
import torch.nn.functional as F

from ts_ssl.models.backbones.relcon.resnet1d import ResNet1D


class RelConModule(pl.LightningModule):
    """Downstream adapter for RelCon checkpoints.

    RelCon pretraining uses MotifDist to rank candidates for the contrastive
    objective, but the downstream representation is the pooled ResNet1D backbone
    embedding. Keeping this adapter backbone-only avoids requiring the MotifDist
    checkpoint during evaluation.
    """

    def __init__(self, cfg: Dict[str, Any]):
        super().__init__()
        self.cfg = cfg

        dcfg = cfg.get("data", {}) or {}
        mcfg = (cfg.get("method", {}) or {}).get("params", {}) or {}
        model_cfg = (cfg.get("model", {}) or {}).get("params", {}) or {}
        channels = int(dcfg.get("channels", dcfg.get("axes", 3)))
        self.encode_normalize = bool(mcfg.get("encode_normalize", False))

        init_conv = dict(model_cfg.get("init_conv", {}))
        init_conv["in_channels"] = int(init_conv.get("in_channels", channels))
        init_maxpool = dict(model_cfg.get("init_maxpool", {"kernel_size": 3, "stride": 2}))
        blocks = list(model_cfg.get("blocks", []))

        self.backbone = ResNet1D(
            finalpool=str(model_cfg.get("finalpool", "avg")),
            init_conv=init_conv,
            init_maxpool=init_maxpool,
            blocks=blocks,
        )
        self.output_dim = self.backbone.output_dim
        self.embed_dim = self.backbone.output_dim

    def forward(self, x: torch.Tensor) -> torch.Tensor:
        return self.encode(x)

    def encode(self, x: torch.Tensor) -> torch.Tensor:
        z = self.backbone(x.float())
        if self.encode_normalize:
            z = F.normalize(z, dim=1)
        return z

    def training_step(self, batch, batch_idx):
        raise RuntimeError("The downstream RelCon adapter is eval-only; pretrain RelCon in the pretraining repo.")

    def configure_optimizers(self):
        return torch.optim.Adam(self.backbone.parameters(), lr=1e-5)
