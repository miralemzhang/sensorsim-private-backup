from __future__ import annotations

from typing import Any, Dict

import math

import pytorch_lightning as pl
import torch
import torch.nn as nn


class ARGRUModule(pl.LightningModule):
    """Autoregressive GRU baseline operating at the patch level.

    Input: x [B, C, T]
    Patches the input into non-overlapping patches of [C * patch_len],
    then predicts next patch from previous patches (MSE).
    """

    def __init__(self, cfg: Dict[str, Any]):
        super().__init__()
        self.cfg = cfg
        mcfg = cfg.get("method", {})
        params = mcfg.get("params", mcfg)
        optim = cfg.get("optim", {})

        dcfg = cfg.get("data", {})
        channels = int(dcfg.get("channels", dcfg.get("axes", 3)))

        self.patch_len = int(params.get("patch_len", 16))
        self.channels = channels
        patch_dim = channels * self.patch_len

        hidden = int(params.get("hidden_size", 256))
        num_layers = int(params.get("num_layers", 2))
        dropout = float(params.get("dropout", 0.0))
        # GRU is intrinsically causal so train/eval distributions match either
        # way; we still expose this knob to match AR-Transformer ablations.
        self.encode_mode = str(params.get("encode_mode", "mean")).lower()

        self.lr = float(optim.get("lr", 1e-3))
        self.weight_decay = float(optim.get("weight_decay", 1e-4))

        self.patch_proj = nn.Linear(patch_dim, hidden)

        self.rnn = nn.GRU(
            input_size=hidden,
            hidden_size=hidden,
            num_layers=num_layers,
            batch_first=True,
            dropout=dropout if num_layers > 1 else 0.0,
        )
        self.head = nn.Linear(hidden, patch_dim)

    def _to_patches(self, x: torch.Tensor) -> torch.Tensor:
        """x: [B, C, T] -> patches: [B, N, C * patch_len]"""
        B, C, T = x.shape
        n_patches = T // self.patch_len
        T_trim = n_patches * self.patch_len
        x = x[:, :, :T_trim]
        x = x.reshape(B, C, n_patches, self.patch_len)
        x = x.permute(0, 2, 1, 3).reshape(B, n_patches, C * self.patch_len)
        return x

    def forward(self, x: torch.Tensor) -> torch.Tensor:
        patches = self._to_patches(x)
        p_in = self.patch_proj(patches[:, :-1, :])
        h, _ = self.rnn(p_in)
        y_hat = self.head(h)
        return y_hat

    def encode(self, x: torch.Tensor) -> torch.Tensor:
        """Return pooled RNN hidden representation [B, H].

        encode_mode: "mean" (all timesteps avg), "last" (final hidden), or
        "mean_late" (avg of the last quarter of timesteps).
        """
        patches = self._to_patches(x)
        p_in = self.patch_proj(patches)
        h, _ = self.rnn(p_in)
        seq_len = h.size(1)
        m = self.encode_mode
        if m == "mean":
            return h.mean(dim=1)
        if m == "last":
            return h[:, -1, :]
        if m == "mean_late":
            start = max(0, seq_len - max(1, seq_len // 4))
            return h[:, start:, :].mean(dim=1)
        raise ValueError(f"Unknown ar_gru encode_mode={self.encode_mode!r}")

    def _step(self, batch, stage: str) -> torch.Tensor:
        x = batch
        patches = self._to_patches(x)
        target = patches[:, 1:, :]
        y_hat = self.forward(x)
        loss = torch.mean((y_hat - target) ** 2)
        self.log(f"{stage}/mse", loss, on_step=True, on_epoch=True, prog_bar=True, sync_dist=True)
        self.log(f"{stage}/loss", loss, on_step=True, on_epoch=True, prog_bar=True, sync_dist=True)
        return loss

    def training_step(self, batch, batch_idx):
        return self._step(batch, "train")

    def validation_step(self, batch, batch_idx):
        self._step(batch, "val")

    def test_step(self, batch, batch_idx):
        self._step(batch, "test")

    def configure_optimizers(self):
        ocfg = self.cfg.get("optim", {})
        lr = float(ocfg.get("lr", self.lr))
        wd = float(ocfg.get("weight_decay", self.weight_decay))
        betas = ocfg.get("betas", (0.9, 0.999))

        optimizer = torch.optim.AdamW(self.parameters(), lr=lr, weight_decay=wd, betas=tuple(betas))

        scfg = ocfg.get("scheduler", {})
        if scfg.get("enabled", True):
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
