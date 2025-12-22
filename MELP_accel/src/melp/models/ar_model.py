# src/melp/models/ar_model.py
from __future__ import annotations

import torch
import torch.nn as nn
from lightning import LightningModule


class ARGRU(LightningModule):
    """
    Minimal autoregressive baseline for accelerometer windows.
    Expects batch dict with key "ecg" (to match your existing pipeline).

    Input:
      batch["ecg"] : Tensor [B, T, C] or [B, C, T]
    Objective:
      predict next-step signal: x[t+1] from x[:t] (teacher forcing)
    """

    def __init__(
        self,
        in_channels: int,
        hidden_size: int = 256,
        num_layers: int = 1,
        lr: float = 3e-4,
        weight_decay: float = 0.0,
    ):
        super().__init__()
        self.save_hyperparameters()

        self.rnn = nn.GRU(
            input_size=in_channels,
            hidden_size=hidden_size,
            num_layers=num_layers,
            batch_first=True,
        )
        self.head = nn.Linear(hidden_size, in_channels)

        self.lr = lr
        self.weight_decay = weight_decay

    @staticmethod
    def _extract_x(batch) -> torch.Tensor:
        if not isinstance(batch, dict) or "ecg" not in batch:
            raise KeyError("ARGRU expects batch to be a dict with key 'ecg'.")

        x = batch["ecg"]
        if not torch.is_tensor(x):
            raise TypeError(f"batch['ecg'] must be a torch.Tensor, got {type(x)}")

        x = x.float()

        if x.ndim == 4:
            if x.shape[1] == 2:
                x = x.reshape(-1, *x.shape[2:])  # [2B, C, T] or [2B, T, C]
            else:
                raise ValueError(f"Unexpected 4D ecg shape {tuple(x.shape)}. Expected [B,2,C,T] or [B,2,T,C].")

        if x.ndim != 3:
            raise ValueError(f"Expected ecg to become 3D, got shape {tuple(x.shape)}")

        # If [B, C, T] -> convert to [B, T, C]
        if x.shape[1] <= 8 and x.shape[2] > x.shape[1]:
            x = x.transpose(1, 2).contiguous()  # [B, T, C]

        # else assume already [B, T, C]
        return x


    def forward(self, x: torch.Tensor) -> torch.Tensor:
        """
        x: [B, T, C]
        returns y_hat: [B, T-1, C] predicting x[:, 1:, :]
        """
        x_in = x[:, :-1, :]          # [B, T-1, C]
        h, _ = self.rnn(x_in)        # [B, T-1, H]
        y_hat = self.head(h)         # [B, T-1, C]
        return y_hat

    def _shared_step(self, batch, stage: str) -> torch.Tensor:
        x = self._extract_x(batch)   # [B, T, C]
        y = x[:, 1:, :]              # [B, T-1, C]
        y_hat = self(x)              # [B, T-1, C]

        loss = torch.mean((y_hat - y) ** 2)

        self.log(f"{stage}/mse", loss, on_step=True, on_epoch=True, prog_bar=True, sync_dist=True)
        return loss

    def training_step(self, batch, batch_idx):
        return self._shared_step(batch, "train")

    def validation_step(self, batch, batch_idx):
        self._shared_step(batch, "val")

    def test_step(self, batch, batch_idx):
        self._shared_step(batch, "test")

    def configure_optimizers(self):
        return torch.optim.AdamW(self.parameters(), lr=self.lr, weight_decay=self.weight_decay)
