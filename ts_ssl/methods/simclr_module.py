"""SimCLR Lightning Module (ts_ssl native).

Canonical input batch: x [B, C, T]
"""

from __future__ import annotations

from typing import Any, Dict, Optional

import torch
import pytorch_lightning as pl

from ts_ssl.models.backbones.psg_modality_encoder_cls import PSGModalityEncoderCLS
from ts_ssl.models.heads.projection import ProjectionHead
from ts_ssl.augmentations.simclr import build_simclr_augmentor
from ts_ssl.losses.nt_xent import nt_xent_loss, nt_xent_loss_with_stats


class SimCLRModule(pl.LightningModule):
    def __init__(self, cfg: Dict[str, Any]):
        super().__init__()
        self.cfg = cfg

        mcfg = cfg.get("method", {})
        params = mcfg.get("params", mcfg)
        optim = cfg.get("optim", {})
        dcfg = cfg.get("data", {})
        enc_cfg = cfg.get("model", {}).get("params", {})

        channels = int(dcfg.get("channels", dcfg.get("axes", 3)))
        window_sec = int(dcfg.get("window_sec", 60))
        hz = int(dcfg.get("hz", 20))

        self.temperature = float(params.get("temperature", 0.1))
        self.log_stats = bool(params.get("log_stats", True))

        self.encoder = PSGModalityEncoderCLS(
            encoder_name=enc_cfg.get("encoder_name", "vit_tiny"),
            freq=hz,
            win_sec=window_sec,
            channel=channels,
            patch_size=int(enc_cfg.get("patch_size", 10)),
            lead_wise=int(enc_cfg.get("lead_wise", 0)),
            patch_size_ch=int(enc_cfg.get("patch_size_ch", 1)),
        )

        self.projection = ProjectionHead(
            proj_dim=int(params.get("proj_dim", 128)),
            hidden_dim=int(params.get("proj_hidden_dim", 2048)),
        )

        self.augmentor = build_simclr_augmentor(params.get("augment", {}))

        self.lr = float(optim.get("lr", 2e-4))
        self.weight_decay = float(optim.get("weight_decay", 0.04))

    def forward(self, x: torch.Tensor) -> torch.Tensor:
        z = self.encoder(x)
        return self.projection(z)

    def encode(self, x: torch.Tensor) -> torch.Tensor:
        """Return raw ViT backbone CLS token [B, D_backbone] for downstream eval.

        IMPORTANT: We bypass `PSGModalityEncoderCLS.proj_head` (the inner
        LayerNorm-Linear-ReLU-Linear-LayerNorm MLP), not just the outer
        `self.projection`. Both were trained for the contrastive task and
        should be discarded at downstream time per standard SimCLR practice.
        Calling `self.encoder(x)` would silently leave the inner proj_head in
        place, returning a 256-d LayerNorm-bound contrastive embedding rather
        than the raw ViT CLS token, which substantially hurts full-finetune.
        """
        return self.encoder.backbone(x)

    def training_step(self, batch, batch_idx):
        x = batch
        x1, x2 = self.augmentor(x)
        p1 = self.forward(x1)
        p2 = self.forward(x2)
        if self.log_stats:
            loss, stats = nt_xent_loss_with_stats(p1, p2, self.temperature)
            self.log("train/loss", loss, prog_bar=True, sync_dist=True)
            self.log("train/pos_sim", stats["pos_sim"], sync_dist=True)
            self.log("train/neg_sim", stats["neg_sim"], sync_dist=True)
        else:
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
