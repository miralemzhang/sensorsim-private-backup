"""1D-CNN encoder (early-fusion, from-scratch).

Compact multichannel time-series CNN in the spirit of:
  Yang et al., "Deep Convolutional Neural Networks on Multichannel Time Series
  for Human Activity Recognition", IJCAI 2015.

Stacked temporal Conv1d blocks over the fused channel axis, then global average
pooling gives a [B, hidden] embedding. A downstream linear head is attached by
the multi-stream pipeline.
"""
from __future__ import annotations

import torch
import torch.nn as nn


class CNN1DEncoder(nn.Module):
    """Input x [B, Cin, T] -> z [B, hidden]."""

    def __init__(
        self,
        in_channels: int,
        *,
        widths: tuple[int, ...] = (64, 128, 128),
        kernel_size: int = 5,
        pool_every: int = 2,
        dropout: float = 0.5,
    ):
        super().__init__()
        layers = []
        prev = in_channels
        for i, w in enumerate(widths):
            layers.append(nn.Conv1d(prev, w, kernel_size, padding=kernel_size // 2))
            layers.append(nn.BatchNorm1d(w))
            layers.append(nn.ReLU(inplace=True))
            if pool_every and (i % pool_every == 0):
                layers.append(nn.MaxPool1d(2))
            prev = w
        self.features = nn.Sequential(*layers)
        self.dropout = nn.Dropout(dropout)
        self.pool = nn.AdaptiveAvgPool1d(1)
        self.out_dim = widths[-1]

    def forward(self, x: torch.Tensor) -> torch.Tensor:
        x = self.features(x.float())          # [B, W, T']
        x = self.pool(x).squeeze(-1)          # [B, W]
        return self.dropout(x)
