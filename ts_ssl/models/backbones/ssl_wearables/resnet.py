from __future__ import annotations

from typing import Iterable

import numpy as np
import torch
from torch import nn
from torch.nn import functional as F


class Downsample(nn.Module):
    """Low-pass downsampling block used in upstream ssl-wearables."""

    def __init__(self, channels: int, factor: int, order: int = 1):
        super().__init__()
        self.stride = int(factor)
        self.padding = int(order * (factor - 1) / 2)

        box_kernel = np.ones(factor, dtype=np.float32)
        kernel = np.ones(factor, dtype=np.float32)
        for _ in range(order):
            kernel = np.convolve(kernel, box_kernel)
        kernel = kernel / np.sum(kernel)
        kernel_t = torch.tensor(kernel, dtype=torch.float32)
        self.register_buffer("kernel", kernel_t[None, None, :].repeat((channels, 1, 1)))

    def forward(self, x: torch.Tensor) -> torch.Tensor:
        return F.conv1d(
            x,
            self.kernel,
            stride=self.stride,
            padding=self.padding,
            groups=x.shape[1],
        )


class SSLWearablesResBlock(nn.Module):
    """Pre-activation residual block from upstream ssl-wearables."""

    def __init__(
        self,
        in_channels: int,
        out_channels: int,
        kernel_size: int = 5,
        stride: int = 1,
        padding: int = 2,
    ):
        super().__init__()
        self.bn1 = nn.BatchNorm1d(in_channels)
        self.bn2 = nn.BatchNorm1d(out_channels)
        self.conv1 = nn.Conv1d(
            in_channels,
            out_channels,
            kernel_size,
            stride,
            padding,
            bias=False,
            padding_mode="circular",
        )
        self.conv2 = nn.Conv1d(
            out_channels,
            out_channels,
            kernel_size,
            stride,
            padding,
            bias=False,
            padding_mode="circular",
        )
        self.relu = nn.ReLU(inplace=True)

    def forward(self, x: torch.Tensor) -> torch.Tensor:
        identity = x
        x = self.relu(self.bn1(x))
        x = self.conv1(x)
        x = self.relu(self.bn2(x))
        x = self.conv2(x)
        return x + identity


def _downsample_output_length(length: int, factor: int, order: int) -> int:
    kernel_size = factor + order * (factor - 1)
    padding = int(order * (factor - 1) / 2)
    return int((length + 2 * padding - kernel_size) / factor + 1)


def _adapt_last_downsample(
    layout: list[tuple[int, int, int, int, int, int]],
    *,
    input_length: int | None,
) -> list[tuple[int, int, int, int, int, int]]:
    if input_length is None or not layout:
        return layout

    length = int(input_length)
    for _, _, _, _, downfactor, downorder in layout[:-1]:
        length = _downsample_output_length(length, downfactor, downorder)

    last = list(layout[-1])
    factor = int(last[4])
    order = int(last[5])
    while factor > 1 and _downsample_output_length(length, factor, order) < 1:
        factor -= 1
    last[4] = factor
    return [*layout[:-1], tuple(last)]


def _upstream_layout(
    resnet_version: int,
    epoch_len: int,
    *,
    input_length: int | None = None,
) -> list[tuple[int, int, int, int, int, int]]:
    if resnet_version == 1:
        if epoch_len == 5:
            layout = [
                (64, 5, 2, 5, 2, 2),
                (128, 5, 2, 5, 2, 2),
                (256, 5, 2, 5, 3, 1),
                (256, 5, 2, 5, 3, 1),
                (512, 5, 0, 5, 3, 1),
            ]
            return _adapt_last_downsample(layout, input_length=input_length)
        if epoch_len == 10:
            layout = [
                (64, 5, 2, 5, 2, 2),
                (128, 5, 2, 5, 2, 2),
                (256, 5, 2, 5, 5, 1),
                (512, 5, 2, 5, 5, 1),
                (1024, 5, 0, 5, 3, 1),
            ]
            return _adapt_last_downsample(layout, input_length=input_length)
        layout = [
            (64, 5, 2, 5, 3, 1),
            (128, 5, 2, 5, 3, 1),
            (256, 5, 2, 5, 5, 1),
            (512, 5, 2, 5, 5, 1),
            (1024, 5, 0, 5, 4, 0),
        ]
        return _adapt_last_downsample(layout, input_length=input_length)
    layout = [
        (64, 5, 2, 5, 3, 1),
        (64, 5, 2, 5, 3, 1),
        (128, 5, 2, 5, 5, 1),
        (128, 5, 2, 5, 5, 1),
        (256, 5, 2, 5, 4, 0),
    ]
    return _adapt_last_downsample(layout, input_length=input_length)


class SSLWearablesResNet(nn.Module):
    """Faithful feature extractor for the upstream ssl-wearables ResNet."""

    def __init__(
        self,
        *,
        n_channels: int,
        resnet_version: int = 1,
        epoch_len: int = 30,
        input_length: int | None = None,
    ):
        super().__init__()
        self.resnet_version = int(resnet_version)
        self.epoch_len = int(epoch_len)

        cfg = _upstream_layout(self.resnet_version, self.epoch_len, input_length=input_length)
        in_channels = int(n_channels)
        feature_extractor: list[nn.Module] = []
        last_channels = in_channels
        for layer_cfg in cfg:
            (
                out_channels,
                conv_kernel_size,
                n_resblocks,
                resblock_kernel_size,
                downfactor,
                downorder,
            ) = layer_cfg
            feature_extractor.append(
                self.make_layer(
                    in_channels=in_channels,
                    out_channels=out_channels,
                    conv_kernel_size=conv_kernel_size,
                    n_resblocks=n_resblocks,
                    resblock_kernel_size=resblock_kernel_size,
                    downfactor=downfactor,
                    downorder=downorder,
                )
            )
            in_channels = out_channels
            last_channels = out_channels

        self.feature_extractor = nn.Sequential(*feature_extractor)
        self.output_dim = int(last_channels)
        self._init_weights()

    @staticmethod
    def make_layer(
        *,
        in_channels: int,
        out_channels: int,
        conv_kernel_size: int,
        n_resblocks: int,
        resblock_kernel_size: int,
        downfactor: int,
        downorder: int = 1,
    ) -> nn.Sequential:
        assert conv_kernel_size % 2 == 1, "Only odd conv kernels are supported."
        assert resblock_kernel_size % 2 == 1, "Only odd residual kernels are supported."

        conv_padding = int((conv_kernel_size - 1) / 2)
        resblock_padding = int((resblock_kernel_size - 1) / 2)
        modules: list[nn.Module] = [
            nn.Conv1d(
                in_channels,
                out_channels,
                conv_kernel_size,
                1,
                conv_padding,
                bias=False,
                padding_mode="circular",
            )
        ]
        for _ in range(n_resblocks):
            modules.append(
                SSLWearablesResBlock(
                    out_channels,
                    out_channels,
                    resblock_kernel_size,
                    1,
                    resblock_padding,
                )
            )
        modules.extend(
            [
                nn.BatchNorm1d(out_channels),
                nn.ReLU(inplace=True),
                Downsample(out_channels, downfactor, downorder),
            ]
        )
        return nn.Sequential(*modules)

    def _init_weights(self) -> None:
        for module in self.modules():
            if isinstance(module, (nn.Conv1d, nn.Linear)):
                nn.init.kaiming_normal_(module.weight, mode="fan_out", nonlinearity="relu")
            elif isinstance(module, nn.BatchNorm1d):
                nn.init.constant_(module.weight, 1)
                nn.init.constant_(module.bias, 0)

    def forward(self, x: torch.Tensor) -> torch.Tensor:
        feats = self.feature_extractor(x)
        return feats.view(x.shape[0], -1)
