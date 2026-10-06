"""IMU2CLIP-aligned symmetric InfoNCE with HML multi-positive masks."""
from __future__ import annotations

import torch
import torch.nn as nn
import torch.nn.functional as F


def positive_mask(
    canonical_ids: list[str],
    normalized_captions: list[str],
    *,
    device: torch.device | None = None,
) -> torch.Tensor:
    if len(canonical_ids) != len(normalized_captions):
        raise ValueError("canonical_ids and normalized_captions must have equal length")
    values = [
        [
            canonical_ids[row] == canonical_ids[column]
            or normalized_captions[row] == normalized_captions[column]
            for column in range(len(canonical_ids))
        ]
        for row in range(len(canonical_ids))
    ]
    return torch.tensor(values, dtype=torch.bool, device=device)


def _multi_positive_direction(logits: torch.Tensor, mask: torch.Tensor, dim: int) -> torch.Tensor:
    if dim not in (0, 1):
        raise ValueError("dim must be 0 or 1")
    if not mask.any(dim=dim).all():
        raise ValueError(f"Every query must have a positive along dim={dim}")
    all_logsumexp = torch.logsumexp(logits, dim=dim)
    positive_logits = logits.masked_fill(~mask, -torch.inf)
    positive_logsumexp = torch.logsumexp(positive_logits, dim=dim)
    return (all_logsumexp - positive_logsumexp).mean()


class SymmetricMultiPositiveInfoNCE(nn.Module):
    """Sum both retrieval directions, matching IMU2CLIP's symmetric-loss scale."""

    def __init__(self, temperature: float = 0.1):
        super().__init__()
        self.temperature = nn.Parameter(torch.tensor(float(temperature)))

    def forward(
        self,
        imu_embeddings: torch.Tensor,
        text_embeddings: torch.Tensor,
        mask: torch.Tensor,
    ) -> tuple[torch.Tensor, dict[str, torch.Tensor]]:
        if imu_embeddings.ndim != 2 or text_embeddings.ndim != 2:
            raise ValueError("Embeddings must both be rank-2")
        if imu_embeddings.shape != text_embeddings.shape:
            raise ValueError(
                f"Embedding shapes must match, got {imu_embeddings.shape}, {text_embeddings.shape}"
            )
        batch_size = imu_embeddings.shape[0]
        if mask.shape != (batch_size, batch_size) or mask.dtype != torch.bool:
            raise ValueError(f"Mask must be bool [{batch_size},{batch_size}], got {mask.shape}")
        imu = F.normalize(imu_embeddings, dim=-1)
        text = F.normalize(text_embeddings, dim=-1)
        scaled_logits = (imu @ text.transpose(0, 1)) / self.temperature
        imu_to_text = _multi_positive_direction(scaled_logits, mask, dim=1)
        text_to_imu = _multi_positive_direction(scaled_logits, mask, dim=0)
        total = imu_to_text + text_to_imu
        return total, {
            "imu_to_text": imu_to_text.detach(),
            "text_to_imu": text_to_imu.detach(),
            "temperature": self.temperature.detach(),
        }


def strict_symmetric_info_nce(
    imu_embeddings: torch.Tensor,
    text_embeddings: torch.Tensor,
    temperature: torch.Tensor | float,
) -> torch.Tensor:
    imu = F.normalize(imu_embeddings, dim=-1)
    text = F.normalize(text_embeddings, dim=-1)
    logits = (imu @ text.transpose(0, 1)) / temperature
    labels = torch.arange(len(logits), device=logits.device)
    # Same dimensional conventions and sum as facebookresearch/imu2clip/lib/loss.py.
    text_to_imu = F.nll_loss(F.log_softmax(logits, dim=0), labels)
    imu_to_text = F.nll_loss(F.log_softmax(logits, dim=1), labels)
    return text_to_imu + imu_to_text
