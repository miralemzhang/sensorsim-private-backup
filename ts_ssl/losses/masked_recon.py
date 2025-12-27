
from __future__ import annotations

import torch


def masked_l1_loss(output: torch.Tensor, target: tuple[torch.Tensor, torch.Tensor], reduction: str = "mean") -> torch.Tensor:
    """Legacy SelfPAB maskedL1.

    target is a tuple (target, mask) where mask is 1 where loss is applied.
    Shapes:
        output: [B, T, D]
        target: [B, T, D]
        mask:   [B, T, D]
    """
    assert isinstance(target, (tuple, list)) and len(target) == 2, "target must be (target, mask)"
    y, mask = target[0], target[1]
    mask_sum = torch.sum(mask, dim=(1, 2))
    mask_sum = torch.where(mask_sum == 0, torch.ones_like(mask_sum), mask_sum)
    res = torch.sum(mask * torch.abs(output - y), dim=(1, 2))
    res = res / mask_sum
    if reduction == "mean":
        return torch.mean(res)
    return res


def masked_l2_loss(output: torch.Tensor, target: tuple[torch.Tensor, torch.Tensor], reduction: str = "mean") -> torch.Tensor:
    """Legacy SelfPAB maskedL2 (MSE) equivalent."""
    assert isinstance(target, (tuple, list)) and len(target) == 2, "target must be (target, mask)"
    y, mask = target[0], target[1]
    mask_sum = torch.sum(mask, dim=(1, 2))
    mask_sum = torch.where(mask_sum == 0, torch.ones_like(mask_sum), mask_sum)
    res = torch.sum(mask * (output - y) ** 2, dim=(1, 2))
    res = res / mask_sum
    if reduction == "mean":
        return torch.mean(res)
    return res
