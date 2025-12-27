from __future__ import annotations

from typing import Any, Dict

import torch
import pytorch_lightning as pl

from ts_ssl.models.backbones.selfpab_spectro_transformer import SpectroTransformerEncoder
from ts_ssl.models.heads.projection import ProjectionHead
from ts_ssl.augmentations.simclr import build_simclr_augmentor
from ts_ssl.losses.nt_xent import nt_xent_loss


class SelfPABModule(pl.LightningModule):
    """SelfPAB slot: spectrogram-based contrastive pretraining.

    Canonical batch: x [B,C,T]
    Representation boundary: spectrogram computed inside the model backbone.
    """

    def __init__(self, cfg: Dict[str, Any]):
        super().__init__()
        self.cfg = cfg
        mcfg = cfg.get("method", {})
        params = mcfg.get("params", mcfg)
        optim = cfg.get("optim", {})
        model_cfg = cfg.get("model", {}).get("params", {})

        self.temperature = float(params.get("temperature", 0.1))

        self.backbone = SpectroTransformerEncoder(
            d_model=int(model_cfg.get("d_model", 256)),
            n_heads=int(model_cfg.get("n_heads", 8)),
            n_layers=int(model_cfg.get("n_layers", 4)),
            dim_feedforward=int(model_cfg.get("dim_feedforward", 512)),
            dropout=float(model_cfg.get("dropout", 0.1)),
            n_fft=int(model_cfg.get("n_fft", 256)),
            hop_length=model_cfg.get("hop_length", None),
        )

        self.projector = ProjectionHead(
            proj_dim=int(params.get("proj_dim", 128)),
            hidden_dim=int(params.get("proj_hidden_dim", 2048)),
        )

        self.augmentor = build_simclr_augmentor(params.get("augment", {}))

        self.lr = float(optim.get("lr", 2e-4))
        self.weight_decay = float(optim.get("weight_decay", 0.04))

    def forward(self, x: torch.Tensor) -> torch.Tensor:
        z = self.backbone(x)
        return self.projector(z)

    def training_step(self, batch, batch_idx):
        x = batch
        x1, x2 = self.augmentor(x)
        p1 = self.forward(x1)
        p2 = self.forward(x2)
        loss = nt_xent_loss(p1, p2, self.temperature)
        self.log("train/loss", loss, prog_bar=True, sync_dist=True)
        return loss

    def validation_step(self, batch, batch_idx):
        x = batch
        x1, x2 = self.augmentor(x)
        p1 = self.forward(x1)
        p2 = self.forward(x2)
        loss = nt_xent_loss(p1, p2, self.temperature)
        self.log("val/loss", loss, prog_bar=True, sync_dist=True)
        return loss

    def configure_optimizers(self):
        return torch.optim.AdamW(self.parameters(), lr=self.lr, weight_decay=self.weight_decay)
