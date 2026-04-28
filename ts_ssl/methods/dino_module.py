from __future__ import annotations

from typing import Any, Dict, List

import torch
import torch.nn as nn
import torch.nn.functional as F
import pytorch_lightning as pl

from ts_ssl.models.backbones.psg_modality_encoder_cls import PSGModalityEncoderCLS
from ts_ssl.augmentations.simclr import build_simclr_augmentor
from ts_ssl.augmentations.dino import DINOAugmentor, DINOCropConfig


class DINOHead(nn.Module):
    """MLP head with lazy input dim inference, as in DINO."""
    def __init__(self, out_dim: int, hidden_dim: int = 2048, bottleneck_dim: int = 256, nlayers: int = 3):
        super().__init__()
        layers: List[nn.Module] = []
        if nlayers == 1:
            layers.append(nn.LazyLinear(bottleneck_dim))
        else:
            layers.append(nn.LazyLinear(hidden_dim))
            layers.append(nn.GELU())
            for _ in range(nlayers - 2):
                layers.append(nn.Linear(hidden_dim, hidden_dim))
                layers.append(nn.GELU())
            layers.append(nn.Linear(hidden_dim, bottleneck_dim))
        self.mlp = nn.Sequential(*layers)
        self.last_layer = nn.utils.weight_norm(nn.Linear(bottleneck_dim, out_dim, bias=False))
        self.last_layer.weight_g.data.fill_(1)
        self.last_layer.weight_g.requires_grad = False  # as commonly done

    def forward(self, x: torch.Tensor) -> torch.Tensor:
        x = self.mlp(x)
        x = F.normalize(x, dim=-1)
        return self.last_layer(x)


@torch.no_grad()
def _update_ema(student: nn.Module, teacher: nn.Module, m: float):
    for ps, pt in zip(student.parameters(), teacher.parameters()):
        pt.data.mul_(m).add_(ps.data, alpha=1.0 - m)


class DINOModule(pl.LightningModule):
    def __init__(self, cfg: Dict[str, Any]):
        super().__init__()
        self.cfg = cfg
        mcfg = cfg.get("method", {})
        params = mcfg.get("params", mcfg)
        optim = cfg.get("optim", {})
        dcfg = cfg.get("data", {})
        enc_cfg = cfg.get("model", {}).get("params", {})
        self.encode_source = str(params.get("encode_source", "student")).lower()
        self.encode_output = str(params.get("encode_output", "backbone")).lower()

        channels = int(dcfg.get("channels", dcfg.get("axes", 3)))
        window_sec = int(dcfg.get("window_sec", 60))
        hz = int(dcfg.get("hz", 20))

        # encoder
        self.student = PSGModalityEncoderCLS(
            encoder_name=enc_cfg.get("encoder_name", "vit_tiny"),
            freq=hz,
            win_sec=window_sec,
            channel=channels,
            patch_size=int(enc_cfg.get("patch_size", 10)),
            lead_wise=int(enc_cfg.get("lead_wise", 0)),
            patch_size_ch=int(enc_cfg.get("patch_size_ch", 1)),
        )
        self.teacher = PSGModalityEncoderCLS(
            encoder_name=enc_cfg.get("encoder_name", "vit_tiny"),
            freq=hz,
            win_sec=window_sec,
            channel=channels,
            patch_size=int(enc_cfg.get("patch_size", 10)),
            lead_wise=int(enc_cfg.get("lead_wise", 0)),
            patch_size_ch=int(enc_cfg.get("patch_size_ch", 1)),
        )
        self.teacher.load_state_dict(self.student.state_dict())
        for p in self.teacher.parameters():
            p.requires_grad = False

        out_dim = int(params.get("out_dim", 65536))
        self.student_head = DINOHead(out_dim=out_dim,
                                     hidden_dim=int(params.get("head_hidden_dim", 2048)),
                                     bottleneck_dim=int(params.get("bottleneck_dim", 256)),
                                     nlayers=int(params.get("head_layers", 3)))
        self.teacher_head = DINOHead(out_dim=out_dim,
                                     hidden_dim=int(params.get("head_hidden_dim", 2048)),
                                     bottleneck_dim=int(params.get("bottleneck_dim", 256)),
                                     nlayers=int(params.get("head_layers", 3)))
        self.teacher_head.load_state_dict(self.student_head.state_dict())
        for p in self.teacher_head.parameters():
            p.requires_grad = False

        # temperatures / centering
        self.student_temp = float(params.get("student_temp", 0.1))
        self.teacher_temp = float(params.get("teacher_temp", 0.04))
        self.center_momentum = float(params.get("center_momentum", 0.9))
        self.register_buffer("center", torch.zeros(1, out_dim))

        self.ema_momentum = float(params.get("ema_momentum", 0.996))

        # augmentor
        base_aug = build_simclr_augmentor(params.get("augment", {}))
        crop_cfg = DINOCropConfig(
            n_global=int(params.get("n_global", 2)),
            n_local=int(params.get("n_local", 6)),
            global_scale=tuple(params.get("global_scale", [0.8, 1.0])),
            local_scale=tuple(params.get("local_scale", [0.2, 0.5])),
        )
        self.augmentor = DINOAugmentor(base_aug, crop_cfg)

        self.lr = float(optim.get("lr", 2e-4))
        self.weight_decay = float(optim.get("weight_decay", 0.04))

        # Initialize lazy layers in both student/teacher heads (teacher not hit by forward()).
        with torch.no_grad():
            dummy_input = torch.randn(1, channels, window_sec * hz)
            dummy_features = self.student(dummy_input)
            self.student_head(dummy_features)
            dummy_features_teacher = self.teacher(dummy_input)
            self.teacher_head(dummy_features_teacher)

    def forward(self, x: torch.Tensor) -> torch.Tensor:
        z = self.student(x)
        return self.student_head(z)

    def encode(self, x: torch.Tensor) -> torch.Tensor:
        """Return the DINO representation for downstream eval.

        IMPORTANT: We bypass `PSGModalityEncoderCLS.proj_head` (the inner
        LayerNorm-Linear-ReLU-Linear-LayerNorm MLP) and the DINO head. Both
        were trained for the self-distillation objective and should be
        discarded at downstream time. Calling `self.student(x)` would silently
        leave the inner proj_head in place, returning a 256-d LayerNorm-bound
        embedding rather than the raw ViT CLS token, which substantially hurts
        full-finetune.
        """
        encoder = self.teacher if self.encode_source == "teacher" else self.student
        if self.encode_output == "backbone":
            return encoder.backbone(x)
        if self.encode_output == "projected":
            return encoder(x)
        raise ValueError(
            "DINO encode_output must be 'backbone' or 'projected', "
            f"got {self.encode_output!r}"
        )

    def _dino_loss(self, student_out: torch.Tensor, teacher_out: torch.Tensor) -> torch.Tensor:
        # student_out/teacher_out: [B, out_dim]
        s = F.log_softmax(student_out / self.student_temp, dim=-1)
        t = F.softmax((teacher_out - self.center) / self.teacher_temp, dim=-1)
        return torch.mean(torch.sum(-t * s, dim=-1))

    def training_step(self, batch, batch_idx):
        x = batch  # [B,C,T]
        crops = self.augmentor(x)
        # first two are global, rest local
        student_outs = []
        for c in crops:
            student_outs.append(self.student_head(self.student(c)))

        with torch.no_grad():
            teacher_outs = []
            for c in crops[:2]:  # only global views for teacher
                teacher_outs.append(self.teacher_head(self.teacher(c)))

        # loss: student on all crops vs teacher on global crops
        loss = 0.0
        n_terms = 0
        for t_out in teacher_outs:
            for s_out in student_outs:
                loss = loss + self._dino_loss(s_out, t_out)
                n_terms += 1
        loss = loss / max(1, n_terms)

        self.log("train/loss", loss, prog_bar=True, sync_dist=True)

        # EMA update teacher
        with torch.no_grad():
            _update_ema(self.student, self.teacher, self.ema_momentum)
            _update_ema(self.student_head, self.teacher_head, self.ema_momentum)

            # update center
            batch_center = torch.mean(torch.cat(teacher_outs, dim=0), dim=0, keepdim=True)
            self.center = self.center * self.center_momentum + batch_center * (1 - self.center_momentum)

        return loss

    def configure_optimizers(self):
        opt = torch.optim.AdamW(self.parameters(), lr=self.lr, weight_decay=self.weight_decay)
        return opt
