
from __future__ import annotations

import math
from dataclasses import dataclass

import torch
import torch.nn as nn


@dataclass
class SelfPABTransformerConfig:
    input_dim: int
    d_model: int = 256
    nhead: int = 8
    dim_feedforward: int = 1024
    num_layers: int = 4
    dropout: float = 0.1
    mlp_hidden: int | None = None  # if None, use d_model
    output_dim: int | None = None  # if None, output_dim = input_dim


class SinusoidalPositionalEncoding(nn.Module):
    def __init__(self, d_model: int, dropout: float = 0.0, max_len: int = 10000):
        super().__init__()
        self.dropout = nn.Dropout(dropout)
        pe = torch.zeros(max_len, d_model)
        position = torch.arange(0, max_len, dtype=torch.float).unsqueeze(1)
        div_term = torch.exp(torch.arange(0, d_model, 2).float() * (-math.log(10000.0) / d_model))
        pe[:, 0::2] = torch.sin(position * div_term)
        pe[:, 1::2] = torch.cos(position * div_term)
        self.register_buffer("pe", pe.unsqueeze(0), persistent=False)  # [1, max_len, d_model]

    def forward(self, x: torch.Tensor) -> torch.Tensor:
        # x: [B, T, D]
        x = x + self.pe[:, : x.size(1)]
        return self.dropout(x)


class SelfPABTransformerEncoder(nn.Module):
    """A faithful, minimal port of SelfPAB's TransformerEncoderNetwork *architecture*.

    This module is an encoder-decoder in the sense that it maps input sequences to
    per-timestep predictions of the same dimensionality (reconstruction).

    Inputs:
        x: [B, T, input_dim]

    Outputs:
        y_hat: [B, T, output_dim] (defaults to input_dim)
    """

    def __init__(self, cfg: SelfPABTransformerConfig):
        super().__init__()
        self.cfg = cfg
        out_dim = cfg.output_dim if cfg.output_dim is not None else cfg.input_dim
        mlp_hidden = cfg.mlp_hidden if cfg.mlp_hidden is not None else cfg.d_model

        self.input_proj = nn.Linear(cfg.input_dim, cfg.d_model)
        self.pos = SinusoidalPositionalEncoding(cfg.d_model, dropout=cfg.dropout)

        enc_layer = nn.TransformerEncoderLayer(
            d_model=cfg.d_model,
            nhead=cfg.nhead,
            dim_feedforward=cfg.dim_feedforward,
            dropout=cfg.dropout,
            batch_first=True,
            norm_first=True,
        )
        self.encoder = nn.TransformerEncoder(enc_layer, num_layers=cfg.num_layers)

        # Prediction head (MLP) to output_dim
        self.pred_head = nn.Sequential(
            nn.Linear(cfg.d_model, mlp_hidden),
            nn.GELU(),
            nn.Dropout(cfg.dropout),
            nn.Linear(mlp_hidden, out_dim),
        )
    
    @torch.no_grad()
    def encode(self, x: torch.Tensor, pool: bool = True) -> torch.Tensor:
        """Encode input sequence into representations.
        
        Args:
            x: [B, T, input_dim] input sequence
            pool: if True, return [B, d_model] pooled over time
                  if False, return [B, T, d_model] per-frame embeddings
                  
        Returns:
            h: [B, d_model] if pool=True, else [B, T, d_model]
        """
        h = self.input_proj(x)      # [B, T, d_model]
        h = self.pos(h)              # [B, T, d_model]
        h = self.encoder(h)          # [B, T, d_model]
        
        if pool:
            h = h.mean(dim=1)        # [B, d_model]
        
        return h

    def forward(self, x: torch.Tensor) -> torch.Tensor:
        # [B,T,in] -> [B,T,d_model]
        h = self.input_proj(x)
        h = self.pos(h)
        h = self.encoder(h)
        y_hat = self.pred_head(h)
        return y_hat
