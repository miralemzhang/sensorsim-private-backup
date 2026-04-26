from __future__ import annotations

from typing import Any

import torch
from torch import nn

from ts_ssl.models.backbones.relcon.resblock import ResBlock


class ResNet1D(nn.Module):
    """1D ResNet encoder ported from the upstream RelCon backbone."""

    def __init__(
        self,
        *,
        finalpool: str,
        init_conv: dict[str, Any],
        init_maxpool: dict[str, Any],
        blocks: list[dict[str, Any]],
    ):
        super().__init__()
        self.finalpool = str(finalpool)

        self.first_block_conv = nn.Conv1d(
            in_channels=int(init_conv["in_channels"]),
            out_channels=int(init_conv["base_filters"]),
            kernel_size=int(init_conv["kernel_size"]),
            stride=int(init_conv["stride"]),
            padding=int(init_conv.get("padding", 0)),
        )
        self.first_block_bn = nn.BatchNorm1d(int(init_conv["base_filters"]))
        self.first_block_relu = nn.ReLU()
        self.first_block_maxpool = nn.MaxPool1d(
            kernel_size=int(init_maxpool["kernel_size"]),
            stride=int(init_maxpool["stride"]),
        )

        layers: list[nn.Module] = []
        for block_cfg in blocks:
            n = int(block_cfg["n"])
            base_filters = int(block_cfg["base_filters"])
            kernel_size = int(block_cfg["kernel_size"])
            stride = int(block_cfg.get("stride", 1))
            in_channels = int(block_cfg["in_channels"])
            for idx in range(n):
                layers.append(
                    ResBlock(
                        in_channels=in_channels if idx == 0 else base_filters,
                        out_channels=base_filters,
                        kernel_size=kernel_size,
                        stride=stride,
                    )
                )
        self.basicblock_list = nn.ModuleList(layers)

        last_channels = int(blocks[-1]["base_filters"]) if blocks else int(init_conv["base_filters"])
        self.output_dim = last_channels

    def forward(self, x: torch.Tensor) -> torch.Tensor:
        out = self.first_block_conv(x)
        out = self.first_block_bn(out)
        out = self.first_block_relu(out)
        out = self.first_block_maxpool(out)

        for block in self.basicblock_list:
            out = block(out)

        if self.finalpool == "avg":
            return out.mean(dim=-1)
        if self.finalpool == "max":
            return out.max(dim=-1).values
        raise ValueError(f"Unsupported finalpool={self.finalpool!r}")
