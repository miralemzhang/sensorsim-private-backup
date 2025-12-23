"""
Projection Head for SimCLR
Standard 2-layer MLP with BatchNorm and ReLU
"""

import torch
import torch.nn as nn
from typing import Optional


class ProjectionHead(nn.Module):
    """
    Projection head for SimCLR contrastive learning.
    
    Standard architecture: Linear -> BatchNorm -> ReLU -> Linear
    
    Args:
        in_dim: Input dimension (encoder output dimension)
        proj_dim: Output projection dimension (typically 128 or 256)
        hidden_dim: Hidden layer dimension (default: same as in_dim)
    """
    
    def __init__(
        self,
        in_dim: int,
        proj_dim: int = 128,
        hidden_dim: Optional[int] = None,
    ):
        super().__init__()
        
        if hidden_dim is None:
            hidden_dim = in_dim
        
        self.projection = nn.Sequential(
            nn.Linear(in_dim, hidden_dim),
            nn.BatchNorm1d(hidden_dim),
            nn.ReLU(inplace=True),
            nn.Linear(hidden_dim, proj_dim),
        )
    
    def forward(self, x: torch.Tensor) -> torch.Tensor:
        """
        Args:
            x: Input tensor of shape (B, in_dim)
        
        Returns:
            Projected tensor of shape (B, proj_dim)
        """
        return self.projection(x)
