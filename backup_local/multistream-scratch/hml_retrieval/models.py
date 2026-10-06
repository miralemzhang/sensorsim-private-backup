"""Random-initialized from-scratch IMU towers for CLIP-space alignment."""
from __future__ import annotations

from copy import deepcopy

import torch
import torch.nn as nn

from ts_ssl_scratch.registry import SCRATCH_MODELS, build_scratch_encoder

BACKBONE_PARAMS = {
    "attend": {
        "hidden_dim": 128,
        "filter_num": 64,
        "filter_size": 5,
        "enc_num_layers": 2,
        "sa_div": 1,
    },
    "tinyhar": {
        "filter_num": 64,
        "cross_channel_interaction_type": "attn",
        "cross_channel_aggregation_type": "FC",
        "temporal_info_interaction_type": "gru",
        "temporal_info_aggregation_type": "FC",
    },
    "deepconvlstm": {
        "num_filters": 64,
        "filter_size": 5,
        "num_conv_layers": 4,
        "lstm_hidden": 128,
        "num_lstm_layers": 2,
        "dropout": 0.5,
    },
    "cnn1d": {
        "widths": [64, 128, 128],
        "kernel_size": 5,
        "dropout": 0.5,
    },
    "transformer": {
        "d_model": 128,
        "patch_len": 10,
        "nhead": 4,
        "num_layers": 4,
        "dim_feedforward": 256,
        "dropout": 0.1,
    },
}
MODALITY_AXES = {"acc": 3, "accgyro": 6}


class IMURetrievalTower(nn.Module):
    """Early-fuse 22 sensor nodes, then project a 128-D HAR feature to CLIP 512-D."""

    def __init__(self, backbone: str, modality: str):
        super().__init__()
        if backbone not in SCRATCH_MODELS:
            raise ValueError(f"Unknown backbone {backbone}; expected {SCRATCH_MODELS}")
        if modality not in MODALITY_AXES:
            raise ValueError(f"Unknown modality {modality}; expected {tuple(MODALITY_AXES)}")
        self.backbone_name = backbone
        self.modality = modality
        self.num_nodes = 22
        self.axes_per_node = MODALITY_AXES[modality]
        self.samples = 200
        in_channels = self.num_nodes * self.axes_per_node
        self.encoder = build_scratch_encoder(
            backbone,
            in_channels=in_channels,
            samples=self.samples,
            params=deepcopy(BACKBONE_PARAMS[backbone]),
        )
        if int(self.encoder.out_dim) != 128:
            raise ValueError(f"{backbone} out_dim={self.encoder.out_dim}; expected 128")
        self.projection = nn.Linear(128, 512, bias=True)

    def forward_features(self, imu: torch.Tensor) -> torch.Tensor:
        expected = (self.num_nodes, self.axes_per_node, self.samples)
        if imu.ndim != 4 or tuple(imu.shape[1:]) != expected:
            raise ValueError(f"Expected IMU [B,{expected}], got {tuple(imu.shape)}")
        batch_size = imu.shape[0]
        fused = imu.reshape(batch_size, self.num_nodes * self.axes_per_node, self.samples)
        features = self.encoder(fused.float())
        if features.shape != (batch_size, 128):
            raise ValueError(f"{self.backbone_name} returned {features.shape}, expected [B,128]")
        return features

    def forward(self, imu: torch.Tensor) -> torch.Tensor:
        projected = self.projection(self.forward_features(imu))
        if projected.shape != (imu.shape[0], 512):
            raise ValueError(f"Projection returned {projected.shape}, expected [B,512]")
        return projected


def parameter_counts(model: IMURetrievalTower) -> dict[str, int]:
    encoder = sum(parameter.numel() for parameter in model.encoder.parameters())
    projection = sum(parameter.numel() for parameter in model.projection.parameters())
    return {"encoder": encoder, "projection": projection, "total": encoder + projection}
