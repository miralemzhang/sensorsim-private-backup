from __future__ import annotations

import torch
import torch.nn as nn


class ProjectionHead(nn.Module):
    """MLP projector with lazy input dim inference.

    Input: (B, D) where D is inferred on first forward.
    Output: (B, proj_dim)
    """

    def __init__(self, proj_dim: int, hidden_dim: int = 2048):
        super().__init__()
        self.projection = nn.Sequential(
            nn.LazyLinear(hidden_dim),
            nn.BatchNorm1d(hidden_dim),
            nn.ReLU(inplace=True),
            nn.Linear(hidden_dim, proj_dim),
        )

    def forward(self, x: torch.Tensor) -> torch.Tensor:
        return self.projection(x)
