
from __future__ import annotations

import torch
import torch.nn.functional as F
import pytorch_lightning as pl

from ts_ssl.models.backbones.melp.ecgfm_accel import ECGFMAccel
from ts_ssl.models.backbones.melp.utils.openclip_loss import ClipLoss
from ts_ssl.augmentations.simclr import build_simclr_augmentor


class MELPModule(pl.LightningModule):
    """Faithful MELP_accel-style objective: reconstruction + CMSC (CLIP-style) between two crops.

    Notes vs legacy:
    - Legacy expects a batch dict with keys: ecg, patient_id, id
    - Here we keep unified dataset and construct this dict inside the module.
    - patient_id is derived from dataset file_idx (requires dataset return_id=True), falling back to batch_idx ids.
    """

    def __init__(self, cfg: dict):
        super().__init__()
        self.cfg = cfg
        mcfg = (cfg.get("method", {}) or {}).get("params", {}) or {}
        dcfg = (cfg.get("data", {}) or {})
        # Canonical channel count comes from data.axes (accelerometer x/y/z or magnitude).
        # data.channels is treated as an optional override.
        self.channels = int(dcfg.get("channels", dcfg.get("axes", 3)))
        self.window_sec = int(dcfg.get("window_sec", 60))
        self.hz = int(dcfg.get("hz", 20))

        # Backbone (requires external dependency fairseq_signals_backbone)
        model_cfg = (cfg.get("model", {}) or {})
        params = (model_cfg.get("params", {}) or {})
        dcfg = cfg.get("data", {})
        num_leads = int(dcfg.get("axes", self.channels))   # C dimension in [B,C,T]
        if int(self.channels) != int(num_leads):
            raise ValueError(
                "MELP requires consistent channel configuration: got data.axes="
                f"{num_leads} but data.channels={self.channels}. "
                "Set only data.axes (recommended) or make them match."
            )
        params["num_leads"] = num_leads       # force consistency with datamodule

        self.backbone = ECGFMAccel(**params)

        # loss weighting
        self.recon_weight = float(mcfg.get("recon_weight", 1.0))
        self.cmsc_weight = float(mcfg.get("cmsc_weight", 1.0))

        # Augmentor to generate 2 crops (reuse simclr augmentations config block)
        self.augment = build_simclr_augmentor(mcfg["augment"])

    def configure_optimizers(self):
        ocfg = (self.cfg.get("optim", {}) or {})
        lr = float(ocfg.get("lr", 2e-4))
        wd = float(ocfg.get("weight_decay", 0.2))
        betas = ocfg.get("betas", (0.9, 0.999))
        opt = torch.optim.AdamW(self.parameters(), lr=lr, weight_decay=wd, betas=tuple(betas))
        return opt

    def _get_ids(self, batch, batch_idx: int) -> torch.Tensor:
        if isinstance(batch, (tuple, list)) and len(batch) == 2 and torch.is_tensor(batch[1]):
            return batch[1].to(self.device).long()
        # fallback: unique ids within batch
        x = batch[0] if isinstance(batch, (tuple, list)) else batch
        B = x.shape[0]
        return (torch.arange(B, device=self.device) + batch_idx * B).long()

    def _extract_x(self, batch) -> torch.Tensor:
        return batch[0] if isinstance(batch, (tuple, list)) else batch

    def _shared_step(self, batch, stage: str):
        x = self._extract_x(batch).to(self.device)  # [B,C,T]
        ids = self._get_ids(batch, 0)  # [B]

        # Build two augmented views
        v1, v2 = self.augment(x)  # each [B,C,T]

        # Legacy ECGFM expects [B, n_crops, N, D] with D=num_leads (channels), N=sequence length.
        def to_ecg(v):
            return v.permute(0, 2, 1).contiguous()  # [B,T,C]

        ecg = torch.stack([to_ecg(v1), to_ecg(v2)], dim=1)  # [B,2,T,C]
        patient_id = torch.stack([ids, ids], dim=1)         # [B,2]
        batch_dict = {"ecg": ecg, "patient_id": patient_id, "id": ids}

        # Forward + recon targets
        out = self.backbone(batch_dict["ecg"], return_target=True)
        recon_loss = F.cross_entropy(out["logits"], out["targets"])

        # CMSC loss (ported from legacy shared_step)
        batch_size = len(batch_dict["id"])
        feats = out["features"]  # [(B*2), D]
        feats = feats.reshape(batch_size, 2, -1)
        ecg_crop_1 = F.normalize(feats[:, 0], p=2, dim=-1)
        ecg_crop_2 = F.normalize(feats[:, 1], p=2, dim=-1)

        pid1 = batch_dict["patient_id"][:, 0].contiguous()
        pid2 = batch_dict["patient_id"][:, 1].contiguous()

        # Distributed setup (compatible with Lightning strategy)
        if torch.distributed.is_available() and torch.distributed.is_initialized():
            world_size = torch.distributed.get_world_size()
            rank = torch.distributed.get_rank()
        else:
            world_size = 1
            rank = 0

        clip = ClipLoss(
            local_loss=True,
            gather_with_grad=True,
            cache_labels=True,
            rank=rank,
            world_size=world_size,
            use_horovod=False,
        )
        logits_1, logits_2 = clip.get_logits(ecg_crop_1, ecg_crop_2, self.backbone.logit_scale.exp())

        if world_size > 1:
            # Lightning-friendly gather for targets
            all_pid1 = self.all_gather(pid1).reshape(-1)
            all_pid2 = self.all_gather(pid2).reshape(-1)
        else:
            all_pid1 = pid1
            all_pid2 = pid2

        targets_1 = (pid1.unsqueeze(1) == all_pid2.unsqueeze(0)).float()
        targets_1[targets_1 == 0] = float("-inf")
        targets_1 = F.softmax(targets_1, dim=-1)

        targets_2 = (pid2.unsqueeze(1) == all_pid1.unsqueeze(0)).float()
        targets_2[targets_2 == 0] = float("-inf")
        targets_2 = F.softmax(targets_2, dim=-1)

        cmsc_loss = (
            -torch.sum(targets_1 * F.log_softmax(logits_1, dim=-1), dim=-1).mean()
            -torch.sum(targets_2 * F.log_softmax(logits_2, dim=-1), dim=-1).mean()
        ) / 2.0

        loss = self.recon_weight * recon_loss + self.cmsc_weight * cmsc_loss

        # Canonical logging
        self.log(f"{stage}/loss", loss, on_step=True, on_epoch=True, prog_bar=True, sync_dist=True)
        self.log(f"{stage}/recon_loss", recon_loss, on_step=True, on_epoch=True, prog_bar=False, sync_dist=True)
        self.log(f"{stage}/cmsc_loss", cmsc_loss, on_step=True, on_epoch=True, prog_bar=False, sync_dist=True)

        return loss

    def encode(self, x: torch.Tensor) -> torch.Tensor:
        """Return pooled MELP representation [B, D] for evaluation.

        Expects x in canonical shape [B, C, T].
        """
        x = x.permute(0, 2, 1).contiguous()
        out = self.backbone(x, normalize=True, return_target=False)
        # prefer pooled contrastive features if present
        for key in ["pooled_contrast", "pooled", "features_pooled", "pooled_features"]:
            if key in out:
                return out[key]
        # fallback: mean pool frame features if available
        if "features" in out:
            f = out["features"]
            return f.mean(dim=1) if f.dim() == 3 else f
        raise RuntimeError(f"Unexpected MELP backbone output keys: {list(out.keys())}")

    def training_step(self, batch, batch_idx):
        return self._shared_step(batch, "train")

    def validation_step(self, batch, batch_idx):
        return self._shared_step(batch, "val")
