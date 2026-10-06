"""1D ResNet encoder with GroupNorm (early-fusion, from-scratch).

Layout matches the repo supervised baseline ``ResNet1DEncoder`` in
``ts_ssl/eval/baseline_models.py`` (stem k=7/s=2, maxpool k=3/s=2, three
stages with ``layers=(2,2,2)``, channels 64-128-256, AdaptiveAvgPool, Linear
to ``emb_dim``). Every ``BatchNorm1d`` is replaced by ``GroupNorm`` so few-shot
finetune does not overwrite pretrained running stats (same reason as
``cnn1d_gn``). Original ``cnn1d`` / BN ResNet in SensorSim are unchanged.

Input x [B, Cin, T] -> z [B, emb_dim]. Default T=200 (20 Hz x 10 s) yields
about 13 frames before GAP.
"""
from __future__ import annotations

from typing import Sequence

import torch
import torch.nn as nn
import torch.nn.functional as F


def _group_norm(num_channels: int, num_groups: int) -> nn.GroupNorm:
    ch = int(num_channels)
    g = int(num_groups)
    if ch % g != 0:
        raise ValueError(
            f"GroupNorm: num_channels={ch} must be divisible by num_groups={g}."
        )
    return nn.GroupNorm(g, ch)


class _BasicBlock1D(nn.Module):
    def __init__(
        self,
        in_ch: int,
        out_ch: int,
        stride: int = 1,
        num_groups: int = 8,
    ):
        super().__init__()
        self.conv1 = nn.Conv1d(
            in_ch, out_ch, kernel_size=3, stride=stride, padding=1, bias=False
        )
        self.gn1 = _group_norm(out_ch, num_groups)
        self.conv2 = nn.Conv1d(
            out_ch, out_ch, kernel_size=3, stride=1, padding=1, bias=False
        )
        self.gn2 = _group_norm(out_ch, num_groups)
        if stride != 1 or in_ch != out_ch:
            self.downsample = nn.Sequential(
                nn.Conv1d(in_ch, out_ch, kernel_size=1, stride=stride, bias=False),
                _group_norm(out_ch, num_groups),
            )
        else:
            self.downsample = None

    def forward(self, x: torch.Tensor) -> torch.Tensor:
        identity = x
        out = F.relu(self.gn1(self.conv1(x)), inplace=True)
        out = self.gn2(self.conv2(out))
        if self.downsample is not None:
            identity = self.downsample(identity)
        return F.relu(out + identity, inplace=True)


class ResNet1DEncoder(nn.Module):
    """Input x [B, Cin, T] -> z [B, emb_dim]."""

    def __init__(
        self,
        in_channels: int,
        *,
        base_channels: int = 64,
        layers: Sequence[int] = (2, 2, 2),
        emb_dim: int = 256,
        dropout: float = 0.5,
        num_groups: int = 8,
    ):
        super().__init__()
        layers = tuple(int(n) for n in layers)
        if len(layers) != 3:
            raise ValueError(f"layers must have 3 stages, got {layers}")
        base_channels = int(base_channels)
        emb_dim = int(emb_dim)
        num_groups = int(num_groups)
        c1 = base_channels
        c2 = base_channels * 2
        c3 = base_channels * 4
        self.stem = nn.Sequential(
            nn.Conv1d(
                in_channels, c1, kernel_size=7, stride=2, padding=3, bias=False
            ),
            _group_norm(c1, num_groups),
            nn.ReLU(inplace=True),
            nn.MaxPool1d(kernel_size=3, stride=2, padding=1),
        )
        self.layer1 = self._make_layer(c1, c1, layers[0], stride=1, num_groups=num_groups)
        self.layer2 = self._make_layer(c1, c2, layers[1], stride=2, num_groups=num_groups)
        self.layer3 = self._make_layer(c2, c3, layers[2], stride=2, num_groups=num_groups)
        self.pool = nn.AdaptiveAvgPool1d(1)
        self.proj = nn.Linear(c3, emb_dim)
        self.dropout = nn.Dropout(dropout)
        self.out_dim = emb_dim

    @staticmethod
    def _make_layer(
        in_ch: int, out_ch: int, n_blocks: int, stride: int, num_groups: int
    ) -> nn.Sequential:
        blocks = [_BasicBlock1D(in_ch, out_ch, stride=stride, num_groups=num_groups)]
        for _ in range(int(n_blocks) - 1):
            blocks.append(_BasicBlock1D(out_ch, out_ch, stride=1, num_groups=num_groups))
        return nn.Sequential(*blocks)

    def forward(self, x: torch.Tensor) -> torch.Tensor:
        x = self.stem(x.float())
        x = self.layer1(x)
        x = self.layer2(x)
        x = self.layer3(x)
        x = self.pool(x).squeeze(-1)
        return self.dropout(self.proj(x))
