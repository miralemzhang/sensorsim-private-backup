"""Attend-and-Discriminate encoder (early-fusion, from-scratch).

Architecture vendored (with attribution) from the official implementation:
  Abedin et al., "Attend and Discriminate: Beyond the State-of-the-Art for
  Human Activity Recognition Using Wearable Sensors", IMWUT 2021.
  https://github.com/AdelaideAuto-IDLab/Attend-And-Discriminate

Only the feature extractor (CNN + GRU + temporal attention) is kept; the
center-loss buffer and classifier of the original are dropped so the module is
a pure encoder returning a [B, hidden_dim] embedding. A downstream linear head
is attached by the multi-stream pipeline.
"""
from __future__ import annotations

import torch
import torch.nn as nn
import torch.nn.functional as F


def _conv1d(ni: int, no: int, ks: int = 1) -> nn.Conv1d:
    conv = nn.Conv1d(ni, no, ks, bias=False)
    nn.init.kaiming_normal_(conv.weight)
    return conv


class _SelfAttention(nn.Module):
    def __init__(self, n_channels: int, div: int):
        super().__init__()
        if n_channels > 1:
            self.query = _conv1d(n_channels, n_channels // div)
            self.key = _conv1d(n_channels, n_channels // div)
        else:
            self.query = _conv1d(n_channels, n_channels)
            self.key = _conv1d(n_channels, n_channels)
        self.value = _conv1d(n_channels, n_channels)
        self.gamma = nn.Parameter(torch.tensor([0.0]))

    def forward(self, x: torch.Tensor) -> torch.Tensor:
        size = x.size()
        x = x.view(*size[:2], -1)
        f, g, h = self.query(x), self.key(x), self.value(x)
        beta = F.softmax(torch.bmm(f.permute(0, 2, 1).contiguous(), g), dim=1)
        o = self.gamma * torch.bmm(h, beta) + x
        return o.view(*size).contiguous()


class _TemporalAttention(nn.Module):
    def __init__(self, hidden_dim: int):
        super().__init__()
        self.fc = nn.Linear(hidden_dim, 1)
        self.sm = nn.Softmax(dim=0)

    def forward(self, x: torch.Tensor) -> torch.Tensor:
        out = self.fc(x).squeeze(2)
        weights_att = self.sm(out).unsqueeze(2)
        return torch.sum(weights_att * x, 0)


class AttendEncoder(nn.Module):
    """CNN + GRU + temporal-attention encoder.

    Input : x [B, Cin, T]   (Cin = K * 3 for early fusion)
    Output: z [B, hidden_dim]
    """

    def __init__(
        self,
        in_channels: int,
        *,
        hidden_dim: int = 128,
        filter_num: int = 64,
        filter_size: int = 5,
        enc_num_layers: int = 2,
        enc_is_bidirectional: bool = False,
        dropout: float = 0.5,
        dropout_rnn: float = 0.25,
        sa_div: int = 1,
    ):
        super().__init__()
        self.conv1 = nn.Conv2d(1, filter_num, (filter_size, 1))
        self.conv2 = nn.Conv2d(filter_num, filter_num, (filter_size, 1))
        self.conv3 = nn.Conv2d(filter_num, filter_num, (filter_size, 1))
        self.conv4 = nn.Conv2d(filter_num, filter_num, (filter_size, 1))
        self.activation = nn.ReLU()
        self.dropout = nn.Dropout(dropout)
        self.rnn = nn.GRU(
            filter_num * in_channels,
            hidden_dim,
            enc_num_layers,
            bidirectional=enc_is_bidirectional,
            dropout=dropout_rnn if enc_num_layers > 1 else 0.0,
        )
        self.ta = _TemporalAttention(hidden_dim)
        self.sa = _SelfAttention(filter_num, sa_div)
        self.out_dim = hidden_dim

    def forward(self, x: torch.Tensor) -> torch.Tensor:
        # [B, Cin, T] -> [B, T, Cin] -> [B, 1, T, Cin]
        x = x.float().permute(0, 2, 1).unsqueeze(1)
        x = self.activation(self.conv1(x))
        x = self.activation(self.conv2(x))
        x = self.activation(self.conv3(x))
        x = self.activation(self.conv4(x))
        refined = torch.cat(
            [self.sa(torch.unsqueeze(x[:, :, t, :], dim=3)) for t in range(x.shape[2])],
            dim=-1,
        )
        x = refined.permute(3, 0, 1, 2)
        x = x.reshape(x.shape[0], x.shape[1], -1)
        x = self.dropout(x)
        outputs, _ = self.rnn(x)
        return self.ta(outputs)
