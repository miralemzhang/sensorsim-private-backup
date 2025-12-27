"""
Vision Transformer (ViT) for 1D time-series data with CLS token support.
Adapted for accelerometer/physiological signals.
"""

import torch
import torch.nn as nn
import math
from typing import Tuple, Optional
from functools import partial


class PatchEmbed1D(nn.Module):
    """
    1D Patch Embedding for time-series data.
    Converts (B, C, T) -> (B, N, D) where N = num_patches
    """
    
    def __init__(
        self,
        seq_len: int = 1920,
        patch_size: int = 40,
        in_channels: int = 12,
        embed_dim: int = 768,
        lead_wise: int = 0,
        patch_size_ch: int = 4,
    ):
        super().__init__()
        self.seq_len = seq_len
        self.patch_size = patch_size
        self.in_channels = in_channels
        self.lead_wise = lead_wise
        self.patch_size_ch = patch_size_ch
        
        if lead_wise == 0:
            # Channel-wise: treat all channels together
            self.num_patches = seq_len // patch_size
            self.proj = nn.Conv1d(
                in_channels, embed_dim,
                kernel_size=patch_size,
                stride=patch_size
            )
        else:
            # Lead-wise: separate patches per channel group
            assert in_channels % patch_size_ch == 0
            self.num_patches = (seq_len // patch_size) * (in_channels // patch_size_ch)
            self.proj = nn.Conv2d(
                1, embed_dim,
                kernel_size=(patch_size_ch, patch_size),
                stride=(patch_size_ch, patch_size)
            )
    
    def forward(self, x: torch.Tensor) -> torch.Tensor:
        """
        Args:
            x: (B, C, T)
        Returns:
            (B, N, D)
        """
        B, C, T = x.shape
        
        if self.lead_wise == 0:
            x = self.proj(x)  # (B, D, N)
            x = x.transpose(1, 2)  # (B, N, D)
        else:
            x = x.unsqueeze(1)  # (B, 1, C, T)
            x = self.proj(x)  # (B, D, C//patch_size_ch, T//patch_size)
            B, D, nC, nT = x.shape
            x = x.permute(0, 2, 3, 1).reshape(B, nC * nT, D)  # (B, N, D)
        
        return x


class Attention(nn.Module):
    """Multi-head self-attention"""
    
    def __init__(
        self,
        dim: int,
        num_heads: int = 8,
        qkv_bias: bool = True,
        attn_drop: float = 0.,
        proj_drop: float = 0.,
    ):
        super().__init__()
        self.num_heads = num_heads
        head_dim = dim // num_heads
        self.scale = head_dim ** -0.5
        
        self.qkv = nn.Linear(dim, dim * 3, bias=qkv_bias)
        self.attn_drop = nn.Dropout(attn_drop)
        self.proj = nn.Linear(dim, dim)
        self.proj_drop = nn.Dropout(proj_drop)
    
    def forward(self, x: torch.Tensor) -> torch.Tensor:
        B, N, C = x.shape
        qkv = self.qkv(x).reshape(B, N, 3, self.num_heads, C // self.num_heads).permute(2, 0, 3, 1, 4)
        q, k, v = qkv[0], qkv[1], qkv[2]
        
        attn = (q @ k.transpose(-2, -1)) * self.scale
        attn = attn.softmax(dim=-1)
        attn = self.attn_drop(attn)
        
        x = (attn @ v).transpose(1, 2).reshape(B, N, C)
        x = self.proj(x)
        x = self.proj_drop(x)
        return x


class MLP(nn.Module):
    """MLP block"""
    
    def __init__(
        self,
        in_features: int,
        hidden_features: Optional[int] = None,
        out_features: Optional[int] = None,
        act_layer: nn.Module = nn.GELU,
        drop: float = 0.,
    ):
        super().__init__()
        out_features = out_features or in_features
        hidden_features = hidden_features or in_features
        
        self.fc1 = nn.Linear(in_features, hidden_features)
        self.act = act_layer()
        self.fc2 = nn.Linear(hidden_features, out_features)
        self.drop = nn.Dropout(drop)
    
    def forward(self, x: torch.Tensor) -> torch.Tensor:
        x = self.fc1(x)
        x = self.act(x)
        x = self.drop(x)
        x = self.fc2(x)
        x = self.drop(x)
        return x


class Block(nn.Module):
    """Transformer block"""
    
    def __init__(
        self,
        dim: int,
        num_heads: int,
        mlp_ratio: float = 4.,
        qkv_bias: bool = True,
        drop: float = 0.,
        attn_drop: float = 0.,
        act_layer: nn.Module = nn.GELU,
        norm_layer: nn.Module = nn.LayerNorm,
    ):
        super().__init__()
        self.norm1 = norm_layer(dim)
        self.attn = Attention(
            dim, num_heads=num_heads, qkv_bias=qkv_bias,
            attn_drop=attn_drop, proj_drop=drop
        )
        self.norm2 = norm_layer(dim)
        mlp_hidden_dim = int(dim * mlp_ratio)
        self.mlp = MLP(
            in_features=dim,
            hidden_features=mlp_hidden_dim,
            act_layer=act_layer,
            drop=drop
        )
    
    def forward(self, x: torch.Tensor) -> torch.Tensor:
        x = x + self.attn(self.norm1(x))
        x = x + self.mlp(self.norm2(x))
        return x


class VisionTransformer1D(nn.Module):
    """
    Vision Transformer for 1D time-series with CLS token.
    
    Args:
        num_leads: Number of input channels
        seq_len: Input sequence length
        patch_size: Patch size in time dimension
        embed_dim: Embedding dimension
        depth: Number of transformer blocks
        num_heads: Number of attention heads
        mlp_ratio: MLP hidden dim ratio
        lead_wise: 0=channel-wise patching, 1=lead-wise patching
        patch_size_ch: Patch size in channel dimension (for lead_wise=1)
    """
    
    def __init__(
        self,
        num_leads: int = 12,
        seq_len: int = 1920,
        patch_size: int = 40,
        embed_dim: int = 768,
        depth: int = 12,
        num_heads: int = 12,
        mlp_ratio: float = 4.,
        qkv_bias: bool = True,
        drop_rate: float = 0.,
        attn_drop_rate: float = 0.,
        lead_wise: int = 0,
        patch_size_ch: int = 4,
        norm_layer: nn.Module = None,
    ):
        super().__init__()
        self.num_leads = num_leads
        self.seq_len = seq_len
        self.patch_size = patch_size
        self.embed_dim = embed_dim
        self.depth = depth
        self.lead_wise = lead_wise
        self.patch_size_ch = patch_size_ch
        
        norm_layer = norm_layer or partial(nn.LayerNorm, eps=1e-6)
        
        # Patch embedding
        self.patch_embed = PatchEmbed1D(
            seq_len=seq_len,
            patch_size=patch_size,
            in_channels=num_leads,
            embed_dim=embed_dim,
            lead_wise=lead_wise,
            patch_size_ch=patch_size_ch,
        )
        num_patches = self.patch_embed.num_patches
        
        # CLS token
        self.cls_token = nn.Parameter(torch.zeros(1, 1, embed_dim))
        
        # Positional embedding (CLS + patches)
        self.pos_embedding = nn.Parameter(torch.zeros(1, num_patches + 1, embed_dim))
        self.pos_drop = nn.Dropout(p=drop_rate)
        
        # Transformer blocks
        self.blocks = nn.ModuleList([
            Block(
                dim=embed_dim,
                num_heads=num_heads,
                mlp_ratio=mlp_ratio,
                qkv_bias=qkv_bias,
                drop=drop_rate,
                attn_drop=attn_drop_rate,
                norm_layer=norm_layer,
            )
            for _ in range(depth)
        ])
        
        self.norm = norm_layer(embed_dim)
        
        # Initialize weights
        nn.init.trunc_normal_(self.cls_token, std=0.02)
        nn.init.trunc_normal_(self.pos_embedding, std=0.02)
        self.apply(self._init_weights)
        
        # For compatibility
        self.width = embed_dim
    
    def _init_weights(self, m):
        if isinstance(m, nn.Linear):
            nn.init.trunc_normal_(m.weight, std=0.02)
            if m.bias is not None:
                nn.init.zeros_(m.bias)
        elif isinstance(m, nn.LayerNorm):
            nn.init.zeros_(m.bias)
            nn.init.ones_(m.weight)
    
    def forward(self, x: torch.Tensor) -> torch.Tensor:
        """
        Forward pass returning CLS token only.
        
        Args:
            x: (B, C, T)
        Returns:
            (B, D) CLS token representation
        """
        B = x.shape[0]
        
        # Patch embedding
        x = self.patch_embed(x)  # (B, N, D)
        
        # Add CLS token
        cls_tokens = self.cls_token.expand(B, -1, -1)
        x = torch.cat([cls_tokens, x], dim=1)  # (B, N+1, D)
        
        # Add positional embedding
        x = x + self.pos_embedding[:, :x.size(1), :]
        x = self.pos_drop(x)
        
        # Apply transformer blocks
        for block in self.blocks:
            x = block(x)
        
        x = self.norm(x)
        
        # Return CLS token
        return x[:, 0]
    
    def forward_encoding(
        self,
        x: torch.Tensor,
        return_sequence: bool = True,
        add_lead_for_patch: bool = False,
    ) -> Tuple[torch.Tensor, Optional[torch.Tensor]]:
        """
        Forward pass that can return both CLS and patch tokens.
        
        Args:
            x: (B, C, T)
            return_sequence: If False, return (cls, None); if True, return (cls, patches)
            add_lead_for_patch: Unused (for compatibility)
        
        Returns:
            (cls, patches) where cls is (B, D) and patches is (B, N, D) or None
        """
        B = x.shape[0]
        
        # Patch embedding
        x = self.patch_embed(x)  # (B, N, D)
        
        # Add CLS token
        cls_tokens = self.cls_token.expand(B, -1, -1)
        x = torch.cat([cls_tokens, x], dim=1)  # (B, N+1, D)
        
        # Add positional embedding
        x = x + self.pos_embedding[:, :x.size(1), :]
        x = self.pos_drop(x)
        
        # Apply transformer blocks
        for block in self.blocks:
            x = block(x)
        
        x = self.norm(x)
        
        if return_sequence:
            cls = x[:, 0]  # (B, D)
            patches = x[:, 1:]  # (B, N, D)
            return cls, patches
        else:
            cls = x[:, 0]
            return cls, None
    
    def _run_blocks(self, x: torch.Tensor) -> torch.Tensor:
        """
        Run transformer blocks on tokens (for DINO masked token processing).
        Expects tokens WITH positional embeddings already added.
        """
        for block in self.blocks:
            x = block(x)
        return self.norm(x)
    
    def to_tokens_2d(
        self,
        x: torch.Tensor,
        patch_size_ch: int,
        patch_size_time: int,
        add_pos: bool = False,
        add_lead: bool = False,
    ) -> Tuple[torch.Tensor, dict]:
        """
        Convert input to patch tokens without CLS (for DINO iBOT).
        
        Args:
            x: (B, C, T)
            patch_size_ch: Patch size in channel dimension
            patch_size_time: Patch size in time dimension
            add_pos: Whether to add positional embeddings
            add_lead: Unused (for compatibility)
        
        Returns:
            (tokens, metadata) where tokens is (B, N, D)
        """
        # Just use patch embedding
        tokens = self.patch_embed(x)  # (B, N, D)
        
        # Optionally add positional embeddings (skip CLS position)
        if add_pos:
            tokens = tokens + self.pos_embedding[:, 1:tokens.size(1)+1, :]
        
        metadata = {
            'num_patches': tokens.size(1),
            'embed_dim': tokens.size(2),
        }
        
        return tokens, metadata


# Factory functions for different ViT sizes

def vit_tiny(**kwargs):
    """Tiny ViT: 192 dim, 12 layers, 3 heads"""
    model = VisionTransformer1D(
        embed_dim=192,
        depth=12,
        num_heads=3,
        mlp_ratio=4,
        qkv_bias=True,
        **kwargs
    )
    return model


def vit_small(**kwargs):
    """Small ViT: 384 dim, 12 layers, 6 heads"""
    model = VisionTransformer1D(
        embed_dim=384,
        depth=12,
        num_heads=6,
        mlp_ratio=4,
        qkv_bias=True,
        **kwargs
    )
    return model


def vit_middle(**kwargs):
    """Middle ViT: 512 dim, 12 layers, 8 heads"""
    model = VisionTransformer1D(
        embed_dim=512,
        depth=12,
        num_heads=8,
        mlp_ratio=4,
        qkv_bias=True,
        **kwargs
    )
    return model


def vit_base(**kwargs):
    """Base ViT: 768 dim, 12 layers, 12 heads"""
    model = VisionTransformer1D(
        embed_dim=768,
        depth=12,
        num_heads=12,
        mlp_ratio=4,
        qkv_bias=True,
        **kwargs
    )
    return model


def vit_large(**kwargs):
    """Large ViT: 1024 dim, 24 layers, 16 heads"""
    model = VisionTransformer1D(
        embed_dim=1024,
        depth=24,
        num_heads=16,
        mlp_ratio=4,
        qkv_bias=True,
        **kwargs
    )
    return model


def vit_xl(**kwargs):
    """XL ViT: 1280 dim, 32 layers, 16 heads"""
    model = VisionTransformer1D(
        embed_dim=1280,
        depth=32,
        num_heads=16,
        mlp_ratio=4,
        qkv_bias=True,
        **kwargs
    )
    return model
