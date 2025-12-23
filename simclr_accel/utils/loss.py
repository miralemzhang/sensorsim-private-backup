"""
NT-Xent (Normalized Temperature-scaled Cross Entropy) Loss
InfoNCE loss for SimCLR contrastive learning
"""

import torch
import torch.nn.functional as F


def nt_xent_loss(
    z1: torch.Tensor,
    z2: torch.Tensor,
    temperature: float = 0.5,
) -> torch.Tensor:
    """
    Compute NT-Xent loss for SimCLR.
    
    For each sample i in the batch:
    - Positive pair: (z1[i], z2[i])
    - Negative pairs: all other samples in the 2B batch (excluding self)
    
    Args:
        z1: Projected embeddings from view 1, shape (B, D)
        z2: Projected embeddings from view 2, shape (B, D)
        temperature: Temperature parameter for scaling
    
    Returns:
        Scalar loss value
    """
    B = z1.shape[0]
    device = z1.device
    
    # Normalize embeddings (L2 normalization for cosine similarity)
    z1 = F.normalize(z1, dim=1)
    z2 = F.normalize(z2, dim=1)
    
    # Concatenate to create 2B batch: [z1; z2]
    z = torch.cat([z1, z2], dim=0)  # (2B, D)
    
    # Compute similarity matrix: (2B, 2B)
    sim_matrix = torch.mm(z, z.T) / temperature  # Cosine similarity scaled by temperature
    
    # Create mask for positive pairs
    # For sample i in first half, positive is at position B+i
    # For sample i in second half, positive is at position i-B
    labels = torch.arange(B, device=device)
    labels = torch.cat([labels + B, labels])  # [B, B+1, ..., 2B-1, 0, 1, ..., B-1]
    
    # Mask out self-similarities (diagonal)
    mask = torch.eye(2 * B, dtype=torch.bool, device=device)
    sim_matrix = sim_matrix.masked_fill(mask, float('-inf'))
    
    # Compute loss using cross-entropy
    # For each row, the correct class is given by labels
    loss = F.cross_entropy(sim_matrix, labels)
    
    return loss


def nt_xent_loss_with_stats(
    z1: torch.Tensor,
    z2: torch.Tensor,
    temperature: float = 0.5,
) -> tuple[torch.Tensor, dict]:
    """
    NT-Xent loss with additional statistics for logging.
    
    Returns:
        loss: Scalar loss value
        stats: Dictionary with 'pos_sim' and 'neg_sim' mean values
    """
    B = z1.shape[0]
    device = z1.device
    
    # Normalize embeddings
    z1 = F.normalize(z1, dim=1)
    z2 = F.normalize(z2, dim=1)
    
    # Concatenate
    z = torch.cat([z1, z2], dim=0)  # (2B, D)
    
    # Similarity matrix
    sim_matrix = torch.mm(z, z.T) / temperature
    
    # Positive pair similarities
    pos_indices = torch.arange(B, device=device)
    pos_sim_1 = sim_matrix[pos_indices, pos_indices + B]
    pos_sim_2 = sim_matrix[pos_indices + B, pos_indices]
    pos_sim = torch.cat([pos_sim_1, pos_sim_2])
    
    # Negative pair similarities (excluding diagonal and positives)
    mask_diag = torch.eye(2 * B, dtype=torch.bool, device=device)
    mask_pos = torch.zeros(2 * B, 2 * B, dtype=torch.bool, device=device)
    mask_pos[pos_indices, pos_indices + B] = True
    mask_pos[pos_indices + B, pos_indices] = True
    mask = mask_diag | mask_pos
    
    neg_sim = sim_matrix[~mask]
    
    # Compute loss
    labels = torch.arange(B, device=device)
    labels = torch.cat([labels + B, labels])
    sim_matrix_masked = sim_matrix.masked_fill(mask_diag, float('-inf'))
    loss = F.cross_entropy(sim_matrix_masked, labels)
    
    stats = {
        'pos_sim': pos_sim.mean().item(),
        'neg_sim': neg_sim.mean().item(),
    }
    
    return loss, stats
