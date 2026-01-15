
from __future__ import annotations

import torch
import torch.nn.functional as F
import pytorch_lightning as pl

from ts_ssl.augmentations.selfpab_masking import randomly_mask_tensor, liu_et_al_mask_swap
from ts_ssl.losses.masked_recon import masked_l1_loss, masked_l2_loss
from ts_ssl.models.backbones.selfpab_transformer_encoder import SelfPABTransformerConfig, SelfPABTransformerEncoder


class SelfPABModule(pl.LightningModule):
    """SelfPAB faithful rebuild: masked reconstruction in (optionally) STFT space.

    Legacy SelfPAB constructs masked inputs (x), clean targets (y), and a loss mask (m),
    then trains a TransformerEncoderNetwork with maskedL1/maskedL2 loss.

    In this refactor we keep the unified dataset returning raw windows [B,C,T],
    and we generate STFT + masks inside the module to avoid method-specific dataloaders.
    """

    def __init__(self, cfg: dict):
        super().__init__()
        self.cfg = cfg

        mcfg = (cfg.get("method", {}) or {}).get("params", {}) or {}
        bcfg = (cfg.get("model", {}) or {}).get("params", {}) or {}
        dcfg = (cfg.get("data", {}) or {})

        self.native_hz = int(dcfg.get("native_hz", 20))
        self.hz = int(dcfg.get("hz", 20))
        self.window_sec = int(dcfg.get("window_sec", 60))
        # Canonical channel count is data.axes; data.channels is treated as an override
        # for non-accelerometer modalities.
        self.channels = int(dcfg.get("channels", dcfg.get("axes", 3)))

        # STFT params (legacy-like defaults)
        self.phase = bool(mcfg.get("phase", False))
        self.n_fft = int(mcfg.get("stft_n_fft", 128))
        self.hop_length = int(mcfg.get("stft_hop_length", self.n_fft // 2))
        self.center = bool(mcfg.get("stft_center", False))

        # Masking params (subset of legacy HUNT4MaskedDataset controls)
        self.time_alter_percentage = float(mcfg.get("time_alter_percentage", 0.15))
        self.time_alter_width = int(mcfg.get("time_alter_width", 3))
        self.time_swap = bool(mcfg.get("time_swap", False))

        self.freq_alter_percentage = float(mcfg.get("freq_alter_percentage", 0.15))
        self.freq_alter_width = int(mcfg.get("freq_alter_width", 3))

        self.flip_prob_time = float(mcfg.get("time_mask_flip_prob", 0.0))
        self.flip_prob_freq = float(mcfg.get("freq_mask_flip_prob", 0.0))

        loss_name = str(mcfg.get("loss", "maskedL1"))
        if loss_name.lower() in {"maskedl2", "masked_l2", "mse"}:
            self._loss_fn = masked_l2_loss
        else:
            self._loss_fn = masked_l1_loss

        # Backbone config: input_dim depends on STFT -> freq bins -> flattened dim
        # We'll infer input_dim with a dummy STFT pass.
        with torch.no_grad():
            dummy = torch.randn(1, self.channels, self.window_sec * self.hz)
            x_in, _, _ = self._make_selfpab_inputs(dummy)
            input_dim = x_in.shape[-1]

        tconfig = SelfPABTransformerConfig(
            input_dim=input_dim,
            d_model = int(bcfg.get("d_model", mcfg.get("d_model", 256))),
            nhead = int(bcfg.get("nhead", mcfg.get("nhead", 8))),
            num_layers = int(bcfg.get("num_layers", mcfg.get("num_layers", 4))),
            dim_feedforward = int(bcfg.get("dim_feedforward", mcfg.get("dim_feedforward", 1024))),
            dropout = float(bcfg.get("dropout", mcfg.get("dropout", 0.1))),
            mlp_hidden = int(bcfg.get("mlp_hidden", mcfg.get("mlp_hidden", 256))),
            output_dim=input_dim,
        )
        self.model = SelfPABTransformerEncoder(tconfig)

    def configure_optimizers(self):
        ocfg = (self.cfg.get("optim", {}) or {})
        lr = float(ocfg.get("lr", 1e-3))
        wd = float(ocfg.get("weight_decay", 0.0))
        betas = ocfg.get("betas", (0.9, 0.999))
        opt = torch.optim.AdamW(self.parameters(), lr=lr, weight_decay=wd, betas=tuple(betas))
        return opt

    def _stft_mag_or_phase(self, x_ct: torch.Tensor) -> torch.Tensor:
        """x_ct: [B,C,T] -> spec: [B, frames, C, F, P] where P=1 (mag) or P=2 (phase cartesian)."""
        B, C, T = x_ct.shape
        x = x_ct.reshape(B * C, T)

        window = torch.hann_window(self.n_fft, device=x.device, dtype=x.dtype)

        stft = torch.stft(
            input=x,
            n_fft=self.n_fft,
            hop_length=self.hop_length,
            win_length=self.n_fft,
            window=window,
            center=self.center,
            return_complex=True,
        )  # [B*C, F, frames]
        Fbins = stft.shape[1]
        frames = stft.shape[2]

        if self.phase:
            # cartesian real/imag -> P=2
            spec = torch.stack([stft.real, stft.imag], dim=-1)  # [B*C, F, frames, 2]
        else:
            mag = torch.abs(stft)
            spec = mag.unsqueeze(-1)  # [B*C, F, frames, 1]

        spec = spec.reshape(B, C, Fbins, frames, spec.shape[-1])  # [B,C,F,frames,P]
        spec = spec.permute(0, 3, 1, 2, 4).contiguous()  # [B,frames,C,F,P]  (legacy T=C? here T=frames)
        return spec

    def _make_selfpab_inputs(self, x: torch.Tensor):
        """Given raw x [B,C,T], produce (x_masked_flat, y_flat, loss_mask_flat)."""
        spec = self._stft_mag_or_phase(x)  # [B, frames, C, F, P]
        y = spec.detach().clone()
        x_aug = spec

        loss_mask = torch.ones_like(y).to(x.device)

        # Time masking or swap along frames axis=1 (legacy axis=0 because they drop batch)
        if self.time_alter_percentage > 0 and self.time_alter_width > 0:
            # operate per-sample: [frames,C,F,P]
            xs = []
            ms = []
            for b in range(x_aug.shape[0]):
                xb = x_aug[b]
                if self.time_swap:
                    xb2, mask = liu_et_al_mask_swap(
                        x=xb,
                        p=self.time_alter_percentage,
                        width=self.time_alter_width,
                        axis=0,
                        limit_range=None
                    )
                else:
                    xb2, mask = randomly_mask_tensor(
                        x=xb,
                        p=self.time_alter_percentage,
                        width=self.time_alter_width,
                        axis=0,
                        prob=0.9,
                        limit_range=None,
                        flip_prob=self.flip_prob_time
                    )
                xs.append(xb2)
                ms.append(mask)
            x_aug = torch.stack(xs, dim=0)
            mask = torch.stack(ms, dim=0)  # [B,frames]
            loss_mask = loss_mask * mask[:, :, None, None, None]

        # Freq masking along F axis=3 in [B,frames,C,F,P] -> per sample use axis=2 (freq) in xb [frames,C,F,P]
        if self.freq_alter_percentage > 0 and self.freq_alter_width > 0:
            xs = []
            ms = []
            for b in range(x_aug.shape[0]):
                xb = x_aug[b]
                xb2, mask = randomly_mask_tensor(
                    x=xb,
                    p=self.freq_alter_percentage,
                    width=self.freq_alter_width,
                    axis=2,
                    prob=0.9,
                    limit_range=None,
                    flip_prob=self.flip_prob_freq
                )
                xs.append(xb2)
                ms.append(mask)
            x_aug = torch.stack(xs, dim=0)
            mask = torch.stack(ms, dim=0)  # [B,F]
            loss_mask = loss_mask * mask[:, None, None, :, None]

        # legacy sets 1 where changes made:
        loss_mask = 1.0 - loss_mask

        # Flatten to [B, frames, D]
        x_flat = x_aug.reshape(x_aug.shape[0], x_aug.shape[1], -1)
        y_flat = y.reshape(y.shape[0], y.shape[1], -1)
        m_flat = loss_mask.reshape(loss_mask.shape[0], loss_mask.shape[1], -1)
        return x_flat, y_flat, m_flat

    def _step(self, batch, stage: str):
        x = batch[0] if isinstance(batch, (tuple, list)) else batch
        x = x.to(self.device)

        x_in, y, mask = self._make_selfpab_inputs(x)
        y_hat = self.model(x_in)
        loss = self._loss_fn(y_hat, (y, mask), reduction="mean")

        self.log(f"{stage}/loss", loss, on_step=True, on_epoch=True, prog_bar=True, sync_dist=True)
        self.log(f"{stage}/masked_recon", loss, on_step=True, on_epoch=True, prog_bar=False, sync_dist=True)
        return loss

    def encode(self, x: torch.Tensor) -> torch.Tensor:
        """Return pooled transformer representation [B, d_model] for evaluation.
        
        Args:
            x: [B, C, T] raw time series input
            
        Returns:
            z: [B, d_model] pooled representation across time frames
        """
        # Convert to STFT representation without masking
        spec = self._stft_mag_or_phase(x)  # [B, frames, C, F, P]
        
        # Flatten to match model input format [B, frames, D] where D = C*F*P
        B, frames, C, F, P = spec.shape
        feat = spec.reshape(B, frames, C * F * P)  # [B, frames, D]
        
        # Get embeddings for all frames at once
        h = self.model.input_proj(feat)  # [B, frames, d_model]
        h = self.model.pos(h)            # [B, frames, d_model]
        h = self.model.encoder(h)        # [B, frames, d_model]
        
        # Pool over time dimension to get single representation per sample
        z = h.mean(dim=1)                # [B, d_model]
        return z

    def training_step(self, batch, batch_idx):
        return self._step(batch, "train")

    def validation_step(self, batch, batch_idx):
        return self._step(batch, "val")
