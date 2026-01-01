from __future__ import annotations

from typing import Any, Dict

import torch
import torch.nn as nn
import pytorch_lightning as pl


class ARGRUModule(pl.LightningModule):
    """Autoregressive GRU baseline.

    Input: x [B, C, T]
    Predict next-step: x[:, :, 1:] from x[:, :, :-1] (MSE).
    """

    def __init__(self, cfg: Dict[str, Any]):
        super().__init__()
        self.cfg = cfg
        mcfg = cfg.get("method", {})
        params = mcfg.get("params", mcfg)
        optim = cfg.get("optim", {})

        dcfg = cfg.get("data", {})
        channels = int(dcfg.get("channels", dcfg.get("axes", 3)))

        hidden = int(params.get("hidden_size", 256))
        num_layers = int(params.get("num_layers", 2))
        dropout = float(params.get("dropout", 0.0))

        self.lr = float(optim.get("lr", 1e-3))
        self.weight_decay = float(optim.get("weight_decay", 1e-4))

        self.rnn = nn.GRU(
            input_size=channels,
            hidden_size=hidden,
            num_layers=num_layers,
            batch_first=True,
            dropout=dropout if num_layers > 1 else 0.0,
        )
        self.head = nn.Linear(hidden, channels)

    def forward(self, x: torch.Tensor) -> torch.Tensor:
        # x: [B, C, T] -> [B, T, C]
        xt = x.permute(0, 2, 1)
        x_in = xt[:, :-1, :]
        h, _ = self.rnn(x_in)
        y_hat = self.head(h)  # [B, T-1, C]
        return y_hat

    @torch.no_grad()
    def encode(self, x: torch.Tensor) -> torch.Tensor:
        """Return pooled RNN hidden representation [B, H]."""
        # x: [B, C, T] -> [B, T, C]
        xt = x.permute(0, 2, 1)
        h, _ = self.rnn(xt)           # [B, T, H]
        return h.mean(dim=1)          # [B, H]

    def _step(self, batch, stage: str) -> torch.Tensor:
        x = batch
        xt = x.permute(0, 2, 1)
        y = xt[:, 1:, :]
        y_hat = self.forward(x)
        loss = torch.mean((y_hat - y) ** 2)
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
        return torch.optim.AdamW(self.parameters(), lr=self.lr, weight_decay=self.weight_decay)
