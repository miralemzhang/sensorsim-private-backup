"""Registry + builder for from-scratch HAR encoders (early fusion).

Each builder returns an ``nn.Module`` mapping x[B, Cin, T] -> z[B, D] and
exposing an integer ``out_dim`` attribute. Per-model structural knobs may be
overridden through the ``params`` mapping (e.g. multistream.scratch.params.*).
"""
from __future__ import annotations

from typing import Any, Dict

import torch.nn as nn

from .encoders import (
    AttendEncoder,
    CNN1DEncoder,
    CNN1DGNEncoder,
    DeepConvLSTMEncoder,
    ResNet1DEncoder,
    TinyHAREncoder,
    TransformerEncoder,
)

SCRATCH_MODELS = (
    "attend",
    "tinyhar",
    "deepconvlstm",
    "cnn1d",
    "cnn1d_gn",
    "transformer",
    "resnet1d",
)


def build_scratch_encoder(
    name: str,
    in_channels: int,
    samples: int,
    params: Dict[str, Any] | None = None,
) -> nn.Module:
    name = str(name).lower()
    p = dict(params or {})
    if name == "attend":
        return AttendEncoder(in_channels, **p)
    if name == "tinyhar":
        return TinyHAREncoder(in_channels, samples, **p)
    if name == "deepconvlstm":
        return DeepConvLSTMEncoder(in_channels, **p)
    if name == "cnn1d":
        return CNN1DEncoder(in_channels, **p)
    if name == "cnn1d_gn":
        return CNN1DGNEncoder(in_channels, **p)
    if name == "transformer":
        return TransformerEncoder(in_channels, samples, **p)
    if name == "resnet1d":
        return ResNet1DEncoder(in_channels, **p)
    raise ValueError(f"Unknown scratch model {name!r}; expected one of {SCRATCH_MODELS}.")
