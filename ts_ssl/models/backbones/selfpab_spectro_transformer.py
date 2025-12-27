from __future__ import annotations

from typing import Optional

import torch
import torch.nn as nn


class SpectroTransformerEncoder(nn.Module):
    """Transformer encoder over spectrogram frames.

    Pipeline:
      x [B,C,T] -> STFT magnitude [B,C,F,TT] -> flatten per time frame -> transformer -> pooled embedding [B,D]

    This is a lightweight, self-contained backbone suitable for SelfPAB-style spectrogram representations.
    """

    def __init__(
        self,
        d_model: int = 256,
        n_heads: int = 8,
        n_layers: int = 4,
        dim_feedforward: int = 512,
        dropout: float = 0.1,
        n_fft: int = 256,
        hop_length: Optional[int] = None,
    ):
        super().__init__()
        self.n_fft = int(n_fft)
        self.hop_length = int(hop_length) if hop_length is not None else self.n_fft // 4

        # Lazy projection from (C*F) -> d_model
        self.in_proj = nn.LazyLinear(d_model)

        enc_layer = nn.TransformerEncoderLayer(
            d_model=d_model,
            nhead=n_heads,
            dim_feedforward=dim_feedforward,
            dropout=dropout,
            activation="gelu",
            batch_first=True,
        )
        self.encoder = nn.TransformerEncoder(enc_layer, num_layers=n_layers)
        self.norm = nn.LayerNorm(d_model)

    def forward(self, x: torch.Tensor) -> torch.Tensor:
        # x: [B,C,T]
        B, C, T = x.shape
        # STFT per channel
        # reshape to (B*C, T)
        xc = x.reshape(B * C, T)
        spec = torch.stft(
            xc,
            n_fft=self.n_fft,
            hop_length=self.hop_length,
            win_length=self.n_fft,
            return_complex=True,
            center=True,
        )
        spec = spec.abs()  # [B*C, F, TT]
        Freq, TT = spec.shape[1], spec.shape[2]
        spec = spec.reshape(B, C, Freq, TT)  # [B,C,F,TT]
        # flatten channels+freq per time frame
        feat = spec.permute(0, 3, 1, 2).reshape(B, TT, C * Freq)  # [B,TT,C*F]
        h = self.in_proj(feat)  # [B,TT,D]
        h = self.encoder(h)
        h = self.norm(h)
        # mean pool over time frames
        return h.mean(dim=1)
