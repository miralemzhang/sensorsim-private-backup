"""TinyHAR encoder (early-fusion, from-scratch).

Architecture vendored (with attribution; see ``_tinyhar_vendor.py``) from:
  Zhou et al., "TinyHAR: A Lightweight Deep Learning Model Designed for Human
  Activity Recognition", ISWC 2022 (Best Paper).
  https://github.com/teco-kit/ISWC22-HAR

The vendored ``TinyHAR_Model`` ends in a linear ``prediction`` layer; we replace
it with Identity so the module returns the [B, 2*filter_num] penultimate
embedding. The authors' recommended block combination is used (the library's
bare "filter" aggregation default has a dim bug for small channel counts).
A downstream linear head is attached by the multi-stream pipeline.
"""
from __future__ import annotations

import torch
import torch.nn as nn

from ._tinyhar_vendor import TinyHAR_Model


class TinyHAREncoder(nn.Module):
    """Input x [B, Cin, T] -> z [B, 2*filter_num]."""

    def __init__(
        self,
        in_channels: int,
        samples: int = 200,
        *,
        filter_num: int = 64,
        cross_channel_interaction_type: str = "attn",
        cross_channel_aggregation_type: str = "FC",
        temporal_info_interaction_type: str = "gru",
        temporal_info_aggregation_type: str = "FC",
    ):
        super().__init__()
        self.body = TinyHAR_Model(
            input_shape=(1, 1, samples, in_channels),
            number_class=1,  # replaced by Identity below; head added downstream
            filter_num=filter_num,
            cross_channel_interaction_type=cross_channel_interaction_type,
            cross_channel_aggregation_type=cross_channel_aggregation_type,
            temporal_info_interaction_type=temporal_info_interaction_type,
            temporal_info_aggregation_type=temporal_info_aggregation_type,
        )
        self.body.prediction = nn.Identity()
        self.out_dim = 2 * filter_num

    def forward(self, x: torch.Tensor) -> torch.Tensor:
        # [B, Cin, T] -> [B, 1, T, Cin]
        x = x.float().permute(0, 2, 1).unsqueeze(1)
        return self.body(x)
