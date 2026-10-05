"""DeepConvLSTM encoder (early-fusion, from-scratch).

Canonical HAR baseline from:
  Ordonez & Roggen, "Deep Convolutional and LSTM Recurrent Neural Networks for
  Multimodal Wearable Activity Recognition", Sensors 2016.
  https://www.mdpi.com/1424-8220/16/1/115

4 temporal conv layers over the [time x channel] grid, then 2 LSTM layers;
the last hidden state is the [B, hidden] embedding. A downstream linear head is
attached by the multi-stream pipeline.
"""
from __future__ import annotations

import torch
import torch.nn as nn


class DeepConvLSTMEncoder(nn.Module):
    """Input x [B, Cin, T] -> z [B, hidden]."""

    def __init__(
        self,
        in_channels: int,
        *,
        num_filters: int = 64,
        filter_size: int = 5,
        num_conv_layers: int = 4,
        lstm_hidden: int = 128,
        num_lstm_layers: int = 2,
        dropout: float = 0.5,
    ):
        super().__init__()
        convs = []
        prev = 1
        for _ in range(num_conv_layers):
            convs.append(nn.Conv2d(prev, num_filters, (filter_size, 1)))
            convs.append(nn.ReLU(inplace=True))
            prev = num_filters
        self.convs = nn.Sequential(*convs)
        self.num_filters = num_filters
        self.in_channels = in_channels
        self.dropout = nn.Dropout(dropout)
        self.lstm = nn.LSTM(
            num_filters * in_channels,
            lstm_hidden,
            num_lstm_layers,
            batch_first=True,
            dropout=dropout if num_lstm_layers > 1 else 0.0,
        )
        self.out_dim = lstm_hidden

    def forward(self, x: torch.Tensor) -> torch.Tensor:
        # [B, Cin, T] -> [B, 1, T, Cin]
        x = x.float().permute(0, 2, 1).unsqueeze(1)
        x = self.convs(x)                     # [B, F, T', Cin]
        b, f, t, c = x.shape
        x = x.permute(0, 2, 1, 3).reshape(b, t, f * c)
        x = self.dropout(x)
        out, _ = self.lstm(x)
        return out[:, -1, :]
