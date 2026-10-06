"""Early-fusion classifier for from-scratch HAR encoders.

Mirrors the interface of ``MultiStreamEncoderClassifier`` (encode_fused /
initialize_head / head / forward) so the existing joint-finetune training loop,
CORAL/DANN domain-alignment losses, evaluation and checkpointing all work
unchanged. The difference from the Inertia-1 path: instead of K independent
per-stream encoders whose embeddings are concatenated, all K sensor streams are
concatenated on the channel axis ([B,K,C,T] -> [B,K*C,T]) and fed to ONE
scratch encoder (early fusion, the native usage of these HAR models).
"""
from __future__ import annotations

from typing import Sequence

import torch
import torch.nn as nn


class EarlyFusionScratchClassifier(nn.Module):
    def __init__(
        self,
        encoder: nn.Module,
        stream_names: Sequence[str],
        num_classes: int,
        *,
        expected_channels: int = 3,
        expected_samples: int = 200,
    ):
        super().__init__()
        names = tuple(str(name) for name in stream_names)
        if not names or len(set(names)) != len(names):
            raise ValueError("stream_names must be non-empty and unique.")
        if int(num_classes) < 2:
            raise ValueError("num_classes must be at least 2.")
        self.encoder = encoder
        for parameter in self.encoder.parameters():
            parameter.requires_grad_(True)
        self.stream_names = names
        self.num_classes = int(num_classes)
        self.expected_channels = int(expected_channels)
        self.expected_samples = int(expected_samples)
        self.head: nn.Linear | None = None

    def _validate_x(self, x: torch.Tensor) -> None:
        if not torch.is_tensor(x):
            raise TypeError(f"x must be a torch.Tensor, got {type(x).__name__}.")
        if x.ndim != 4:
            raise ValueError(f"x must have shape [B,K,C,T], got {tuple(x.shape)}.")
        _, k, c, t = x.shape
        if k != len(self.stream_names):
            raise ValueError(f"Expected {len(self.stream_names)} streams {self.stream_names}, got K={k}.")
        if c != self.expected_channels:
            raise ValueError(f"Expected C={self.expected_channels} accelerometer axes, got C={c}.")
        if t != self.expected_samples:
            raise ValueError(f"Expected T={self.expected_samples} samples (20 Hz x 10 sec), got T={t}.")

    def encode_fused(self, x: torch.Tensor) -> torch.Tensor:
        self._validate_x(x)
        b, k, c, t = x.shape
        fused = x.reshape(b, k * c, t).float()   # stream-major channel concat
        z = self.encoder(fused)
        if z.ndim != 2 or z.shape[0] != b:
            raise ValueError(f"Scratch encoder returned {tuple(z.shape)}; expected [B,D].")
        return z

    @torch.no_grad()
    def initialize_head(self, sample_x: torch.Tensor) -> int:
        was_training = self.training
        self.eval()
        fused = self.encode_fused(sample_x)
        fused_dim = int(fused.shape[-1])
        self.head = nn.Linear(fused_dim, self.num_classes).to(
            device=fused.device, dtype=fused.dtype
        )
        self.train(was_training)
        return fused_dim

    def forward(self, x: torch.Tensor) -> torch.Tensor:
        if self.head is None:
            raise RuntimeError("Fusion head is uninitialized; call initialize_head(sample_x) first.")
        return self.head(self.encode_fused(x))
