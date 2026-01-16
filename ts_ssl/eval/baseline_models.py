from __future__ import annotations

from dataclasses import dataclass
from typing import Literal, Optional

import torch
from torch import nn
import torch.nn.functional as F

from ts_ssl.models.backbones.vit1d_cls import VisionTransformer1D


class _BasicBlock1D(nn.Module):
    def __init__(self, in_ch: int, out_ch: int, stride: int = 1):
        super().__init__()
        self.conv1 = nn.Conv1d(in_ch, out_ch, kernel_size=3, stride=stride, padding=1, bias=False)
        self.bn1 = nn.BatchNorm1d(out_ch)
        self.conv2 = nn.Conv1d(out_ch, out_ch, kernel_size=3, stride=1, padding=1, bias=False)
        self.bn2 = nn.BatchNorm1d(out_ch)

        self.downsample: Optional[nn.Module]
        if stride != 1 or in_ch != out_ch:
            self.downsample = nn.Sequential(
                nn.Conv1d(in_ch, out_ch, kernel_size=1, stride=stride, bias=False),
                nn.BatchNorm1d(out_ch),
            )
        else:
            self.downsample = None

    def forward(self, x: torch.Tensor) -> torch.Tensor:
        identity = x

        out = self.conv1(x)
        out = self.bn1(out)
        out = F.relu(out, inplace=True)

        out = self.conv2(out)
        out = self.bn2(out)

        if self.downsample is not None:
            identity = self.downsample(identity)

        out = out + identity
        out = F.relu(out, inplace=True)
        return out


class ResNet1DEncoder(nn.Module):
    """Small ResNet-style 1D CNN encoder for (B, C, T) signals."""

    def __init__(
        self,
        in_channels: int,
        base_channels: int = 64,
        layers: tuple[int, int, int] = (2, 2, 2),
        emb_dim: int = 256,
    ):
        super().__init__()
        self.stem = nn.Sequential(
            nn.Conv1d(in_channels, base_channels, kernel_size=7, stride=2, padding=3, bias=False),
            nn.BatchNorm1d(base_channels),
            nn.ReLU(inplace=True),
            nn.MaxPool1d(kernel_size=3, stride=2, padding=1),
        )

        c1 = base_channels
        c2 = base_channels * 2
        c3 = base_channels * 4

        self.layer1 = self._make_layer(c1, c1, n_blocks=layers[0], stride=1)
        self.layer2 = self._make_layer(c1, c2, n_blocks=layers[1], stride=2)
        self.layer3 = self._make_layer(c2, c3, n_blocks=layers[2], stride=2)

        self.pool = nn.AdaptiveAvgPool1d(1)
        self.proj = nn.Linear(c3, emb_dim)

    def _make_layer(self, in_ch: int, out_ch: int, n_blocks: int, stride: int) -> nn.Module:
        blocks = [_BasicBlock1D(in_ch, out_ch, stride=stride)]
        for _ in range(n_blocks - 1):
            blocks.append(_BasicBlock1D(out_ch, out_ch, stride=1))
        return nn.Sequential(*blocks)

    def forward(self, x: torch.Tensor) -> torch.Tensor:
        # x: [B, C, T]
        x = self.stem(x)
        x = self.layer1(x)
        x = self.layer2(x)
        x = self.layer3(x)
        x = self.pool(x).squeeze(-1)  # [B, C]
        x = self.proj(x)
        return x


class ResNet1DClassifier(nn.Module):
    def __init__(
        self,
        in_channels: int,
        num_classes: int,
        base_channels: int = 64,
        layers: tuple[int, int, int] = (2, 2, 2),
        emb_dim: int = 256,
        dropout: float = 0.0,
    ):
        super().__init__()
        self.encoder = ResNet1DEncoder(
            in_channels=in_channels,
            base_channels=base_channels,
            layers=layers,
            emb_dim=emb_dim,
        )
        self.drop = nn.Dropout(dropout)
        self.head = nn.Linear(emb_dim, num_classes)

    def forward(self, x: torch.Tensor) -> torch.Tensor:
        z = self.encoder(x)
        z = self.drop(z)
        return self.head(z)


class ViT1DEncoder(nn.Module):
    """ViT-style transformer encoder for 1D signals using the repo's VisionTransformer1D."""

    def __init__(
        self,
        in_channels: int,
        seq_len: int,
        patch_size: int = 10,
        embed_dim: int = 192,
        depth: int = 12,
        num_heads: int = 3,
        mlp_ratio: float = 4.0,
        drop_rate: float = 0.0,
        attn_drop_rate: float = 0.0,
        lead_wise: int = 0,
        patch_size_ch: int = 1,
        out_dim: int = 256,
    ):
        super().__init__()
        self.vit = VisionTransformer1D(
            num_leads=in_channels,
            seq_len=seq_len,
            patch_size=patch_size,
            embed_dim=embed_dim,
            depth=depth,
            num_heads=num_heads,
            mlp_ratio=mlp_ratio,
            qkv_bias=True,
            drop_rate=drop_rate,
            attn_drop_rate=attn_drop_rate,
            lead_wise=lead_wise,
            patch_size_ch=patch_size_ch,
        )
        self.proj = nn.Linear(embed_dim, out_dim)

    def forward(self, x: torch.Tensor) -> torch.Tensor:
        # VisionTransformer1D returns CLS token [B, embed_dim]
        h = self.vit(x)
        return self.proj(h)


class ViT1DClassifier(nn.Module):
    def __init__(
        self,
        in_channels: int,
        seq_len: int,
        num_classes: int,
        patch_size: int = 10,
        embed_dim: int = 192,
        depth: int = 12,
        num_heads: int = 3,
        mlp_ratio: float = 4.0,
        drop_rate: float = 0.0,
        attn_drop_rate: float = 0.0,
        lead_wise: int = 0,
        patch_size_ch: int = 1,
        emb_dim: int = 256,
        dropout: float = 0.0,
    ):
        super().__init__()
        self.encoder = ViT1DEncoder(
            in_channels=in_channels,
            seq_len=seq_len,
            patch_size=patch_size,
            embed_dim=embed_dim,
            depth=depth,
            num_heads=num_heads,
            mlp_ratio=mlp_ratio,
            drop_rate=drop_rate,
            attn_drop_rate=attn_drop_rate,
            lead_wise=lead_wise,
            patch_size_ch=patch_size_ch,
            out_dim=emb_dim,
        )
        self.drop = nn.Dropout(dropout)
        self.head = nn.Linear(emb_dim, num_classes)

    def forward(self, x: torch.Tensor) -> torch.Tensor:
        z = self.encoder(x)
        z = self.drop(z)
        return self.head(z)


BaselineModelName = Literal["cnn", "vit"]


@dataclass(frozen=True)
class BaselineModelSpec:
    name: BaselineModelName
    in_channels: int
    seq_len: int
    num_classes: int


def build_baseline_classifier(name: BaselineModelName, *, in_channels: int, seq_len: int, num_classes: int, cfg: dict) -> nn.Module:
    """Factory that builds a supervised classifier for a given dataset."""

    scfg = (cfg.get("eval_motion", {}) or {}).get("supervised", {}) or {}
    mcfg = (scfg.get("model", {}) or {})

    if name == "cnn":
        base_channels = int(mcfg.get("cnn_base_channels", 64))
        layers = tuple(mcfg.get("cnn_layers", [2, 2, 2]))
        emb_dim = int(mcfg.get("cnn_emb_dim", 256))
        dropout = float(mcfg.get("dropout", 0.0))
        return ResNet1DClassifier(
            in_channels=in_channels,
            num_classes=num_classes,
            base_channels=base_channels,
            layers=layers,  # type: ignore[arg-type]
            emb_dim=emb_dim,
            dropout=dropout,
        )

    if name == "vit":
        patch_size = int(mcfg.get("vit_patch_size", 10))
        embed_dim = int(mcfg.get("vit_embed_dim", 192))
        depth = int(mcfg.get("vit_depth", 12))
        num_heads = int(mcfg.get("vit_num_heads", 3))
        mlp_ratio = float(mcfg.get("vit_mlp_ratio", 4.0))
        drop_rate = float(mcfg.get("vit_drop_rate", 0.0))
        attn_drop_rate = float(mcfg.get("vit_attn_drop_rate", 0.0))
        lead_wise = int(mcfg.get("vit_lead_wise", 0))
        patch_size_ch = int(mcfg.get("vit_patch_size_ch", 1))
        emb_dim = int(mcfg.get("vit_out_dim", 256))
        dropout = float(mcfg.get("dropout", 0.0))

        return ViT1DClassifier(
            in_channels=in_channels,
            seq_len=seq_len,
            num_classes=num_classes,
            patch_size=patch_size,
            embed_dim=embed_dim,
            depth=depth,
            num_heads=num_heads,
            mlp_ratio=mlp_ratio,
            drop_rate=drop_rate,
            attn_drop_rate=attn_drop_rate,
            lead_wise=lead_wise,
            patch_size_ch=patch_size_ch,
            emb_dim=emb_dim,
            dropout=dropout,
        )

    raise ValueError(f"Unknown baseline model name: {name}")
