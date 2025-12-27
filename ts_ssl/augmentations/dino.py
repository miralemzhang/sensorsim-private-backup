from __future__ import annotations

from dataclasses import dataclass
from typing import List, Tuple

import torch

from ts_ssl.augmentations.simclr import SimCLRAugmentor


@dataclass
class DINOCropConfig:
    # number and sizes of crops (in fraction of T)
    n_global: int = 2
    n_local: int = 6
    global_scale: Tuple[float, float] = (0.8, 1.0)
    local_scale: Tuple[float, float] = (0.2, 0.5)


def _random_crop_1d(x: torch.Tensor, scale: Tuple[float, float]) -> torch.Tensor:
    """Random temporal crop. x: [B, C, T]"""
    B, C, T = x.shape
    min_s, max_s = scale
    crop_len = int(torch.empty(1).uniform_(min_s, max_s).item() * T)
    crop_len = max(1, min(T, crop_len))
    if crop_len == T:
        return x
    start = torch.randint(0, T - crop_len + 1, (1,)).item()
    return x[:, :, start:start+crop_len]


def _pad_or_resize_to_T(x: torch.Tensor, T: int) -> torch.Tensor:
    # simple right-pad / truncate to match T (keeps canonical batch shape)
    if x.shape[-1] == T:
        return x
    if x.shape[-1] > T:
        return x[:, :, :T]
    pad = T - x.shape[-1]
    return torch.nn.functional.pad(x, (0, pad))


class DINOAugmentor:
    """Multi-crop DINO augmentation producing list of crops, each [B,C,T]."""

    def __init__(self, base_aug: SimCLRAugmentor, crop_cfg: DINOCropConfig):
        self.base_aug = base_aug
        self.crop_cfg = crop_cfg

    def __call__(self, x: torch.Tensor) -> List[torch.Tensor]:
        B, C, T = x.shape
        outs: List[torch.Tensor] = []

        for _ in range(self.crop_cfg.n_global):
            c = _random_crop_1d(x, self.crop_cfg.global_scale)
            c = _pad_or_resize_to_T(c, T)
            outs.append(self.base_aug._augment(c))

        for _ in range(self.crop_cfg.n_local):
            c = _random_crop_1d(x, self.crop_cfg.local_scale)
            c = _pad_or_resize_to_T(c, T)
            outs.append(self.base_aug._augment(c))

        return outs
