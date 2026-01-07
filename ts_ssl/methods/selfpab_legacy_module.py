"""
Wrapper for loading legacy SelfPAB checkpoints (from SelfPAB_2 codebase).

This module reconstructs the original TransformerEncoderNetwork architecture
to load checkpoints trained with SelfPAB_2/upstream.py and provides an encode()
method compatible with the ts_ssl evaluation pipeline.
"""

from __future__ import annotations

import math
import torch
import torch.nn as nn
import pytorch_lightning as pl


# ============================================================================
# Positional Encoding (matching SelfPAB_2/src/models.py)
# ============================================================================

class AbsolutePositionalEncoding(nn.Module):
    """Sinusoidal positional encoding matching SelfPAB_2 implementation."""

    def __init__(self, d_model, dropout=0.0, max_len=10000, batch_first=True):
        super().__init__()
        self.dropout_prob = dropout
        self.dropout = nn.Dropout(p=dropout)

        position = torch.arange(max_len).unsqueeze(1)
        div_term = torch.exp(torch.arange(0, d_model, 2) * (-math.log(10000.0) / d_model))
        pe = torch.zeros(max_len, 1, d_model)
        pe[:, 0, 0::2] = torch.sin(position * div_term)
        pe[:, 0, 1::2] = torch.cos(position * div_term)
        if batch_first:
            pe = pe.permute(1, 0, 2)  # [1, max_len, d_model]
        self.register_buffer('pe', pe)
        self.batch_first = batch_first

    def forward(self, x):
        if isinstance(x, list):
            x, _ = x
        if not self.batch_first:
            pe = self.pe[:x.size(0)]
        else:
            pe = self.pe[:, :x.size(1)]
        if self.dropout_prob != 0.0:
            return self.dropout(pe)
        return pe


class InputEmbeddingPosEncoding(nn.Module):
    """Combined input embedding and positional encoding matching SelfPAB_2."""

    def __init__(self, input_dim, d_model, dropout=0.0):
        super().__init__()
        self.lin_proj_layer = nn.Linear(input_dim, d_model)
        self.pos_encoder = AbsolutePositionalEncoding(d_model, dropout=dropout)

    def forward(self, x):
        pe_x = self.pos_encoder(x)
        x_proj = self.lin_proj_layer(x[0] if isinstance(x, list) else x)
        return x_proj + pe_x


# ============================================================================
# Legacy TransformerEncoderNetwork (matching SelfPAB_2 checkpoint structure)
# ============================================================================

class LegacyTransformerEncoderNetwork(nn.Module):
    """
    Reconstructed TransformerEncoderNetwork matching SelfPAB_2 checkpoint structure.

    State dict keys:
        - emb.lin_proj_layer.weight/bias
        - emb.pos_encoder.pe
        - transformer_encoder.layers.{i}.self_attn.*
        - transformer_encoder.layers.{i}.linear1/linear2.*
        - transformer_encoder.layers.{i}.norm1/norm2.*
        - prediction_head.mlp.out_layer.weight/bias
    """

    def __init__(self, args):
        super().__init__()
        self.emb = InputEmbeddingPosEncoding(
            input_dim=args['input_dim'],
            d_model=args['d_model'],
            dropout=args.get('dropout', 0.1)
        )

        encoder_layer = nn.TransformerEncoderLayer(
            d_model=args['d_model'],
            nhead=args['nhead'],
            dim_feedforward=args['dim_feedforward'],
            dropout=args['dropout'],
            activation='relu',
            batch_first=True
        )
        self.transformer_encoder = nn.TransformerEncoder(
            encoder_layer,
            num_layers=args['n_encoder_layers']
        )

        # Prediction head (for reconstruction during pretraining)
        # Structure matches SelfPAB_2: prediction_head.mlp.out_layer
        self.prediction_head = nn.ModuleDict({
            'mlp': nn.ModuleDict({
                'out_layer': nn.Linear(args['d_model'], args['output_dim'])
            })
        })

    def forward(self, x):
        x = self.emb(x)
        x = self.transformer_encoder(x)
        x = self.prediction_head['mlp']['out_layer'](x)
        return x

    def encode(self, x):
        """Return pooled representation [B, d_model]."""
        h = self.emb(x)
        h = self.transformer_encoder(h)
        return h.mean(dim=1)  # Mean pool over time


# ============================================================================
# Lightning Module for ts_ssl evaluation pipeline
# ============================================================================

class SelfPABLegacyModule(pl.LightningModule):
    """
    Lightning module for loading legacy SelfPAB checkpoints and running evaluation.

    This module:
    1. Reconstructs the original TransformerEncoderNetwork architecture
    2. Applies STFT transform matching the original training config
    3. Provides encode() method for linear probe evaluation

    Expected checkpoint structure (from SelfPAB_2):
        - hyper_parameters.args containing model config
        - state_dict with keys matching LegacyTransformerEncoderNetwork
    """

    def __init__(self, cfg: dict):
        super().__init__()
        self.cfg = cfg
        self.save_hyperparameters()

        mcfg = (cfg.get("method", {}) or {}).get("params", {}) or {}
        dcfg = (cfg.get("data", {}) or {})

        # STFT params (must match training config)
        self.n_fft = int(mcfg.get("stft_n_fft", 64))
        self.hop_length = int(mcfg.get("stft_hop_length", 8))
        self.center = bool(mcfg.get("stft_center", False))
        self.phase = bool(mcfg.get("phase", False))
        self.channels = int(dcfg.get("axes", 3))

        # Model architecture (must match checkpoint)
        model_args = {
            'input_dim': int(mcfg.get("input_dim", 99)),
            'd_model': int(mcfg.get("d_model", 512)),
            'nhead': int(mcfg.get("nhead", 8)),
            'dim_feedforward': int(mcfg.get("dim_feedforward", 1024)),
            'n_encoder_layers': int(mcfg.get("n_encoder_layers", 4)),
            'dropout': float(mcfg.get("dropout", 0.1)),
            'output_dim': int(mcfg.get("output_dim", 99)),
        }
        self.model = LegacyTransformerEncoderNetwork(model_args)
        self._d_model = model_args['d_model']

    def _stft_transform(self, x: torch.Tensor) -> torch.Tensor:
        """
        Apply STFT transform matching SelfPAB training.

        Args:
            x: [B, C, T] raw accelerometer signal

        Returns:
            spec: [B, frames, features] where features = C * freq_bins
        """
        B, C, T = x.shape
        x_flat = x.reshape(B * C, T)

        window = torch.hann_window(self.n_fft, device=x.device, dtype=x.dtype)

        stft = torch.stft(
            input=x_flat,
            n_fft=self.n_fft,
            hop_length=self.hop_length,
            win_length=self.n_fft,
            window=window,
            center=self.center,
            return_complex=True,
        )  # [B*C, freq_bins, frames]

        # Take magnitude
        mag = torch.abs(stft)  # [B*C, freq_bins, frames]

        # Reshape: [B, C, freq_bins, frames] -> [B, frames, C * freq_bins]
        freq_bins = mag.shape[1]
        frames = mag.shape[2]
        mag = mag.reshape(B, C, freq_bins, frames)
        mag = mag.permute(0, 3, 1, 2)  # [B, frames, C, freq_bins]
        mag = mag.reshape(B, frames, C * freq_bins)  # [B, frames, features]

        return mag

    @torch.no_grad()
    def encode(self, x: torch.Tensor) -> torch.Tensor:
        """
        Encode raw signal to pooled representation.

        Args:
            x: [B, C, T] raw accelerometer signal (C=channels, T=time samples)

        Returns:
            z: [B, d_model] pooled representation
        """
        # Apply STFT
        spec = self._stft_transform(x)  # [B, frames, features]

        # Get embeddings through transformer
        h = self.model.emb(spec)  # [B, frames, d_model]
        h = self.model.transformer_encoder(h)  # [B, frames, d_model]

        # Pool over time
        z = h.mean(dim=1)  # [B, d_model]
        return z

    def forward(self, x):
        """Full forward pass including prediction head."""
        spec = self._stft_transform(x)
        return self.model(spec)

    def training_step(self, batch, batch_idx):
        # Not used for evaluation, but required by Lightning
        x = batch[0] if isinstance(batch, (tuple, list)) else batch
        y_hat = self.forward(x)
        return torch.tensor(0.0)

    def validation_step(self, batch, batch_idx):
        # Not used for evaluation
        return torch.tensor(0.0)

    def configure_optimizers(self):
        # Not used for evaluation
        ocfg = (self.cfg.get("optim", {}) or {})
        lr = float(ocfg.get("lr", 1e-4))
        return torch.optim.AdamW(self.parameters(), lr=lr)

    def load_state_dict(self, state_dict, strict=True):
        """
        Override to handle checkpoint keys without 'model.' prefix.

        SelfPAB_2 checkpoints have keys like 'emb.lin_proj_layer.weight'
        but this module has keys like 'model.emb.lin_proj_layer.weight'.
        """
        # Check if keys need remapping (checkpoint has no 'model.' prefix)
        sample_key = next(iter(state_dict.keys()), "")
        if sample_key and not sample_key.startswith("model."):
            # Remap keys: add 'model.' prefix
            new_state_dict = {}
            for k, v in state_dict.items():
                new_key = f"model.{k}"
                new_state_dict[new_key] = v
            state_dict = new_state_dict

        return super().load_state_dict(state_dict, strict=strict)
