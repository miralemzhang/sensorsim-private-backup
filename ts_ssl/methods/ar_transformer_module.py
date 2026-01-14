from __future__ import annotations

from typing import Any, Dict

import torch
import torch.nn as nn
import pytorch_lightning as pl
import math


class PositionalEncoding(nn.Module):
    """Sinusoidal positional encoding for transformer."""
    
    def __init__(self, d_model: int, max_len: int = 5000):
        super().__init__()
        position = torch.arange(max_len).unsqueeze(1)
        div_term = torch.exp(torch.arange(0, d_model, 2) * (-math.log(10000.0) / d_model))
        pe = torch.zeros(1, max_len, d_model)
        pe[0, :, 0::2] = torch.sin(position * div_term)
        pe[0, :, 1::2] = torch.cos(position * div_term)
        self.register_buffer('pe', pe)

    def forward(self, x: torch.Tensor) -> torch.Tensor:
        # x: [B, T, C]
        return x + self.pe[:, :x.size(1), :]


class ARTransformerModule(pl.LightningModule):
    """Autoregressive Transformer baseline.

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

        # Transformer parameters
        d_model = int(params.get("d_model", 256))
        nhead = int(params.get("n_heads", 8))
        num_layers = int(params.get("n_layers", 2))
        dim_feedforward = int(params.get("d_ff", d_model * 4))
        dropout = float(params.get("dropout", 0.1))

        self.lr = float(optim.get("lr", 1e-3))
        self.weight_decay = float(optim.get("weight_decay", 1e-4))

        # Project input channels to d_model
        self.input_projection = nn.Linear(channels, d_model)
        
        # Positional encoding
        self.pos_encoder = PositionalEncoding(d_model)
        
        # Transformer encoder with causal masking
        encoder_layer = nn.TransformerEncoderLayer(
            d_model=d_model,
            nhead=nhead,
            dim_feedforward=dim_feedforward,
            dropout=dropout,
            batch_first=True,
            norm_first=True  # Pre-LN architecture for better training stability
        )
        self.transformer = nn.TransformerEncoder(encoder_layer, num_layers=num_layers)
        
        # Output projection
        self.head = nn.Linear(d_model, channels)
        
        self.d_model = d_model

    def _generate_causal_mask(self, sz: int) -> torch.Tensor:
        """Generate causal mask for autoregressive prediction."""
        mask = torch.triu(torch.ones(sz, sz), diagonal=1).bool()
        return mask

    def forward(self, x: torch.Tensor) -> torch.Tensor:
        # x: [B, C, T] -> [B, T, C]
        xt = x.permute(0, 2, 1)
        x_in = xt[:, :-1, :]  # [B, T-1, C]
        
        # Project to d_model
        h = self.input_projection(x_in)  # [B, T-1, d_model]
        
        # Add positional encoding
        h = self.pos_encoder(h)
        
        # Generate causal mask
        seq_len = h.size(1)
        causal_mask = self._generate_causal_mask(seq_len).to(h.device)
        
        # Apply transformer with causal masking
        h = self.transformer(h, mask=causal_mask, is_causal=True)  # [B, T-1, d_model]
        
        # Project to output
        y_hat = self.head(h)  # [B, T-1, C]
        return y_hat

    @torch.no_grad()
    def encode(self, x: torch.Tensor) -> torch.Tensor:
        """Return pooled transformer hidden representation [B, d_model]."""
        # x: [B, C, T] -> [B, T, C]
        xt = x.permute(0, 2, 1)
        
        # Project to d_model
        h = self.input_projection(xt)  # [B, T, d_model]
        
        # Add positional encoding
        h = self.pos_encoder(h)
        
        # Apply transformer (no causal mask needed for encoding full sequence)
        h = self.transformer(h)  # [B, T, d_model]
        
        return h.mean(dim=1)  # [B, d_model]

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