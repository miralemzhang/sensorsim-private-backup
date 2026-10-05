"""Transformer encoder (early-fusion, from-scratch).

Standard time-series Transformer baseline: a Conv1d patch embedding over the
fused channel axis, learnable positional embedding, a stack of
``nn.TransformerEncoderLayer`` blocks (Vaswani et al., 2017), then mean pooling
over tokens gives a [B, d_model] embedding. A downstream linear head is attached
by the multi-stream pipeline.
"""
from __future__ import annotations

import torch
import torch.nn as nn


class TransformerEncoder(nn.Module):
    """Input x [B, Cin, T] -> z [B, d_model]."""

    def __init__(
        self,
        in_channels: int,
        samples: int = 200,
        *,
        d_model: int = 128,
        patch_len: int = 10,
        nhead: int = 4,
        num_layers: int = 4,
        dim_feedforward: int = 256,
        dropout: float = 0.1,
    ):
        super().__init__()
        if samples % patch_len != 0:
            raise ValueError(f"samples ({samples}) must be divisible by patch_len ({patch_len}).")
        self.n_tokens = samples // patch_len
        self.patch_embed = nn.Conv1d(in_channels, d_model, kernel_size=patch_len, stride=patch_len)
        self.pos = nn.Parameter(torch.zeros(1, self.n_tokens, d_model))
        nn.init.trunc_normal_(self.pos, std=0.02)
        layer = nn.TransformerEncoderLayer(
            d_model=d_model, nhead=nhead, dim_feedforward=dim_feedforward,
            dropout=dropout, activation="gelu", batch_first=True,
        )
        self.encoder = nn.TransformerEncoder(layer, num_layers=num_layers)
        self.norm = nn.LayerNorm(d_model)
        self.out_dim = d_model

    def forward(self, x: torch.Tensor) -> torch.Tensor:
        x = self.patch_embed(x.float())        # [B, d_model, N]
        x = x.permute(0, 2, 1)                  # [B, N, d_model]
        if x.shape[1] != self.n_tokens:
            raise ValueError(f"expected {self.n_tokens} tokens, got {x.shape[1]}.")
        x = x + self.pos
        x = self.encoder(x)
        return self.norm(x.mean(dim=1))
