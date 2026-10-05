"""1D-CNN encoder with GroupNorm (early-fusion, from-scratch).

Same stack as ``cnn1d.CNN1DEncoder`` (Yang et al., IJCAI 2015 style) except
each ``BatchNorm1d`` is replaced by ``GroupNorm``. Batch-independent stats so
few-shot finetune does not overwrite pretrained running mean/var on 4–12
sample batches.

Default ``num_groups=8`` divides the stock widths (64, 128, 128). This file is
a new model name (``cnn1d_gn``); the original BN ``cnn1d`` is unchanged.
"""
from __future__ import annotations

import torch
import torch.nn as nn


def _group_norm(num_channels: int, num_groups: int) -> nn.GroupNorm:
    ch = int(num_channels)
    g = int(num_groups)
    if ch % g != 0:
        raise ValueError(
            f"GroupNorm: num_channels={ch} must be divisible by num_groups={g}."
        )
    return nn.GroupNorm(g, ch)


class CNN1DGNEncoder(nn.Module):
    """Input x [B, Cin, T] -> z [B, hidden]."""

    def __init__(
        self,
        in_channels: int,
        *,
        widths: tuple[int, ...] = (64, 128, 128),
        kernel_size: int = 5,
        pool_every: int = 2,
        dropout: float = 0.5,
        num_groups: int = 8,
    ):
        super().__init__()
        widths = tuple(int(w) for w in widths)
        layers = []
        prev = in_channels
        for i, w in enumerate(widths):
            layers.append(nn.Conv1d(prev, w, kernel_size, padding=kernel_size // 2))
            layers.append(_group_norm(w, num_groups))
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
