from __future__ import annotations

import math
from typing import Any, Dict

import pytorch_lightning as pl
import torch
import torch.nn as nn

from ts_ssl.augmentations.ssl_wearables import make_ssl_wearables_tasks
from ts_ssl.models.backbones.ssl_wearables.resnet import SSLWearablesResNet


class SSLWearablesModule(pl.LightningModule):
    """ts_ssl-native 3-task ssl-wearables style pretraining."""

    def __init__(self, cfg: Dict[str, Any]):
        super().__init__()
        self.cfg = cfg

        mcfg = (cfg.get("method", {}) or {}).get("params", {}) or {}
        dcfg = cfg.get("data", {}) or {}
        model_cfg = (cfg.get("model", {}) or {}).get("params", {}) or {}
        optim_cfg = cfg.get("optim", {}) or {}

        channels = int(dcfg.get("channels", dcfg.get("axes", 3)))
        self.backbone = SSLWearablesResNet(
            n_channels=channels,
            resnet_version=int(model_cfg.get("resnet_version", 1)),
            epoch_len=int(model_cfg.get("epoch_len", dcfg.get("window_sec", 30))),
            input_length=int(dcfg.get("window_sec", 30) * dcfg.get("hz", 20)),
        )
        self.embed_dim = self.backbone.output_dim

        self.aot_head = nn.Linear(self.embed_dim, 2)
        self.permute_head = nn.Linear(self.embed_dim, 2)
        self.time_warp_head = nn.Linear(self.embed_dim, 2)

        self.positive_ratio = float(mcfg.get("positive_ratio", 0.5))
        self.n_perm_segments = int(mcfg.get("n_perm_segments", 4))
        self.min_perm_segment_len = int(mcfg.get("min_perm_segment_len", 10))
        self.time_warp_sigma = float(mcfg.get("time_warp_sigma", 0.2))
        self.loss_reduction = str(mcfg.get("loss_reduction", "mean"))

        self.lr = float(optim_cfg.get("lr", 1e-3))
        self.weight_decay = float(optim_cfg.get("weight_decay", 0.0))

    def encode(self, x: torch.Tensor) -> torch.Tensor:
        return self.backbone(x)

    def _compute_logits(self, views: dict[str, torch.Tensor]) -> dict[str, torch.Tensor]:
        stacked = torch.cat([views["aot"], views["permute"], views["time_warp"]], dim=0)
        embeddings = self.backbone(stacked)
        z_aot, z_perm, z_tw = torch.chunk(embeddings, chunks=3, dim=0)
        return {
            "aot": self.aot_head(z_aot),
            "permute": self.permute_head(z_perm),
            "time_warp": self.time_warp_head(z_tw),
        }

    def _step(self, batch, stage: str) -> torch.Tensor:
        x = batch[0] if isinstance(batch, (tuple, list)) else batch
        x = x.float()

        views, labels = make_ssl_wearables_tasks(
            x,
            positive_ratio=self.positive_ratio,
            n_perm_segments=self.n_perm_segments,
            min_perm_segment_len=self.min_perm_segment_len,
            time_warp_sigma=self.time_warp_sigma,
        )
        views = {name: view.to(self.device, non_blocking=True) for name, view in views.items()}
        labels = {name: target.to(self.device, non_blocking=True) for name, target in labels.items()}
        logits = self._compute_logits(views)

        aot_loss = nn.functional.cross_entropy(logits["aot"], labels["aot"], reduction=self.loss_reduction)
        perm_loss = nn.functional.cross_entropy(
            logits["permute"], labels["permute"], reduction=self.loss_reduction
        )
        time_warp_loss = nn.functional.cross_entropy(
            logits["time_warp"], labels["time_warp"], reduction=self.loss_reduction
        )
        loss = (aot_loss + perm_loss + time_warp_loss) / 3.0

        aot_acc = (logits["aot"].argmax(dim=1) == labels["aot"]).float().mean()
        perm_acc = (logits["permute"].argmax(dim=1) == labels["permute"]).float().mean()
        time_warp_acc = (logits["time_warp"].argmax(dim=1) == labels["time_warp"]).float().mean()
        mean_acc = (aot_acc + perm_acc + time_warp_acc) / 3.0

        self.log(f"{stage}/loss", loss, prog_bar=True, sync_dist=True)
        self.log(f"{stage}/acc", mean_acc, prog_bar=(stage == "val"), sync_dist=True)
        self.log(f"{stage}/aot_loss", aot_loss, sync_dist=True)
        self.log(f"{stage}/permute_loss", perm_loss, sync_dist=True)
        self.log(f"{stage}/time_warp_loss", time_warp_loss, sync_dist=True)
        self.log(f"{stage}/aot_acc", aot_acc, sync_dist=True)
        self.log(f"{stage}/permute_acc", perm_acc, sync_dist=True)
        self.log(f"{stage}/time_warp_acc", time_warp_acc, sync_dist=True)
        return loss

    def training_step(self, batch, batch_idx):
        return self._step(batch, "train")

    def validation_step(self, batch, batch_idx):
        return self._step(batch, "val")

    def forward(self, x: torch.Tensor) -> dict[str, torch.Tensor]:
        views, _ = make_ssl_wearables_tasks(
            x,
            positive_ratio=self.positive_ratio,
            n_perm_segments=self.n_perm_segments,
            min_perm_segment_len=self.min_perm_segment_len,
            time_warp_sigma=self.time_warp_sigma,
        )
        return self._compute_logits(views)

    def configure_optimizers(self):
        ocfg = self.cfg.get("optim", {}) or {}
        name = str(ocfg.get("name", "adam")).lower()
        lr = float(ocfg.get("lr", self.lr))
        wd = float(ocfg.get("weight_decay", self.weight_decay))
        betas = tuple(ocfg.get("betas", (0.9, 0.999)))

        if name == "adamw":
            optimizer = torch.optim.AdamW(self.parameters(), lr=lr, weight_decay=wd, betas=betas)
        else:
            optimizer = torch.optim.Adam(self.parameters(), lr=lr, weight_decay=wd, betas=betas)

        scfg = ocfg.get("scheduler", {}) or {}
        if scfg.get("enabled", False):
            warmup_steps = int(scfg.get("warmup_steps", 500))
            min_lr_ratio = float(scfg.get("min_lr_ratio", 0.01))

            def lr_lambda(current_step: int):
                if current_step < warmup_steps:
                    return float(current_step) / float(max(1, warmup_steps))
                progress = float(current_step - warmup_steps) / float(
                    max(1, self.trainer.estimated_stepping_batches - warmup_steps)
                )
                progress = min(1.0, max(0.0, progress))
                return min_lr_ratio + (1.0 - min_lr_ratio) * 0.5 * (1.0 + math.cos(math.pi * progress))

            scheduler = torch.optim.lr_scheduler.LambdaLR(optimizer, lr_lambda)
            return {
                "optimizer": optimizer,
                "lr_scheduler": {
                    "scheduler": scheduler,
                    "interval": "step",
                    "frequency": 1,
                },
            }

        return optimizer
