import torch
try:
    import ipdb
except ImportError:
    ipdb = None
import yaml
import math
import numpy as np
from typing import List, Any
from collections import defaultdict
import torch.nn as nn
import torch.nn.functional as F
from transformers import AutoModel, AutoTokenizer, T5EncoderModel
from sklearn.metrics import roc_auc_score, precision_recall_curve, accuracy_score, f1_score
# Commented out - not used in DiNO
# from melp.backbone.resnet1d import ResNet18, ResNet34, ResNet50, ResNet101
from vit1d_cls import vit_tiny, vit_small, vit_middle, vit_base
# from melp.backbone.pooling import AttentionPool2d
# from melp.utils.openclip_loss import ClipLoss
# from melp.paths import PROMPT_PATH, DATASET_LABELS_PATH

from pytorch_lightning import LightningModule
from timm.optim import create_optimizer_v2
from cosine_annealing_warmup import CosineAnnealingWarmupRestarts



############################################
class PSGModalityEncoder(nn.Module):
    """
    function：backbone → optional down-conv → optional att-pool / proj → L2-norm
    usage：emb = encoder(x)  # (bz, proj_out)

    Note: This is only for the three contrastive learning based methods!!!!!

    """
    def __init__(self, *,
                 encoder_name: str,
                 proj_out: int      = 256,
                 proj_hidden: int   = 512,
                 freq: int          = 64,
                 win_sec: int       = 30,
                 channel: int       = 11, 
                 lead_wise = 0,
                 patch_size = 40, 
                 patch_size_ch = 4,
                 use_lead_embedding: bool = True,  # NEW: whether to use lead embedding in ViT

                 is_proj_head = 1,
                ):
        super().__init__()
        token_len  = freq * win_sec         # e.g. 64×30 = 1920
        spacial_dim = token_len // 16       # ResNet down sample 4×4=16

        self.token_len = token_len
        self.patch_size = patch_size
        print("###############", patch_size, token_len)
        # -------- build backbone --------
        if "resnet" in encoder_name:
            if encoder_name == "resnet18":
                self.backbone = ResNet18(in_ch = channel)
                in_ch = 512
            elif encoder_name == "resnet34":
                self.backbone = ResNet34(in_ch = channel); in_ch = 512
            elif encoder_name == "resnet50":
                self.backbone = ResNet50(in_ch = channel); in_ch = 2048
            elif encoder_name == "resnet101":
                self.backbone = ResNet101(in_ch = channel); in_ch = 2048

            self.downproj   = nn.Conv1d(in_ch, proj_out, kernel_size=1)
            self.att_pool   = AttentionPool2d(spacial_dim=spacial_dim,
                                              embed_dim=proj_out,
                                              num_heads=4,
                                              output_dim=proj_out)
            
            self.proj_head  = None         

        elif "vit" in encoder_name and encoder_name != "pretrained-vit":
            if encoder_name == "vit_tiny":
                self.backbone = vit_tiny(num_leads=channel, seq_len = token_len, patch_size = patch_size, lead_wise = lead_wise, patch_size_ch = patch_size_ch, use_lead_embedding = use_lead_embedding)
            elif encoder_name == "vit_small":
                self.backbone = vit_small(num_leads=channel, seq_len = token_len, patch_size = patch_size, lead_wise = lead_wise, patch_size_ch = patch_size_ch, use_lead_embedding = use_lead_embedding)
            elif encoder_name == "vit_middle":
                self.backbone = vit_middle(num_leads=channel, seq_len = token_len, patch_size = patch_size, lead_wise = lead_wise, patch_size_ch = patch_size_ch, use_lead_embedding = use_lead_embedding)
            elif encoder_name == "vit_base":
                self.backbone = vit_base(num_leads=channel, seq_len = token_len, patch_size = patch_size, lead_wise = lead_wise, patch_size_ch = patch_size_ch, use_lead_embedding = use_lead_embedding)

            d_model         = self.backbone.width
            self.downproj   = None          # ViT dont use 1×1 conv
            self.att_pool   = None
            if is_proj_head == 1:
                self.proj_head  = nn.Sequential(
                    nn.Linear(d_model, proj_hidden),
                    nn.LayerNorm(proj_hidden),
                    nn.ReLU(inplace=True),
                    nn.Linear(proj_hidden, proj_out),
                    nn.LayerNorm(proj_out),
                )
            else:
                self.proj_head = None
        else:
            raise ValueError(f"Unknown encoder_name: {encoder_name}")

        self.avgpool = nn.AdaptiveAvgPool1d(1)  
    
    # ——— forward ———
    def forward(self, x, normalize = True, is_patch = False):                    # x: (bz, C, L)
        h = self.backbone(x, is_patch = is_patch)                # (bz, 512, L′) or (bz, N, D)
        
        if is_patch == False:
            if self.downproj is not None:       # ResNet branch
                h = self.downproj(h)            # (bz, proj_out, L′)
                if self.att_pool is not None:
                    h, _ = self.att_pool(h)     # (bz, 1, proj_out)
                    h  = h.squeeze(1)           # (bz, proj_out)
                else:                           # avg-pool
                    h  = self.avgpool(h).squeeze(-1)
            else:                               # ViT branch
                if self.proj_head is not None:
                    h = self.proj_head(h)           # (bz, proj_out)\

        if normalize == True:
            return F.normalize(h, dim=-1)
        else:
            return h




class BasePretrainModel(LightningModule):
    def __init__(self, 
                 psg_encoder_name: str = "resnet18",
                 text_encoder_name: str = "google/flan-t5-base",
                 fusion_decoder_name: str = 'cross-attn',
                 shared_emb_dim: int = 256,
                 lr: float = 2e-4,
                 weight_decay: float = 0.2,
                 training_steps_per_epoch: int = 7000,
                 max_epochs: int = 100,
                 *args,
                 **kwargs):
        super().__init__()
        self.save_hyperparameters()
        self.psg_encoder_name = psg_encoder_name
        self.text_encoder_name = text_encoder_name
        self.fusion_decoder_name = fusion_decoder_name
        self.shared_emb_dim = shared_emb_dim
        self.lr = lr
        self.weight_decay = weight_decay
        self.training_steps_per_epoch = training_steps_per_epoch
        self.max_epochs = max_epochs
        print("############ scheduler setting, max_epoch:", self.max_epochs)
        self.warmup_epochs = 0.1 * self.max_epochs
        self.proj_out = shared_emb_dim
        self.proj_hidden = 256

        
        assert self.training_steps_per_epoch > 1, "training_steps_per_epoch must be greater than 1"
   
    def configure_optimizers(self):
        optimizer = torch.optim.AdamW(
            self.parameters(),
            lr=self.lr,
            weight_decay=self.weight_decay,
            betas=(0.9, 0.95),
        )
    
        total_steps  = int(self.training_steps_per_epoch * self.max_epochs)
        warmup_steps = int(round(self.training_steps_per_epoch * self.warmup_epochs))
        warmup_steps = max(0, warmup_steps)  
        decay_steps  = max(1, total_steps - warmup_steps)
        print("******** warmup steps", warmup_steps)
        print("******** total steps", total_steps)
        if warmup_steps > 0:

            warmup = torch.optim.lr_scheduler.LinearLR(
                optimizer,
                start_factor=0.01,
                end_factor=1.0,
                total_iters=warmup_steps,
            )

            cosine = torch.optim.lr_scheduler.CosineAnnealingLR(
                optimizer,
                T_max=decay_steps,
                eta_min=1e-8,
            )
            sched = torch.optim.lr_scheduler.SequentialLR(
                optimizer,
                schedulers=[warmup, cosine],
                milestones=[warmup_steps],
            )
        else:

            sched = torch.optim.lr_scheduler.CosineAnnealingLR(
                optimizer,
                T_max=decay_steps,
                eta_min=1e-8,
            )
    
        scheduler = {
            "scheduler": sched,
            "interval": "step",   
            "frequency": 1,
        }
        return [optimizer], [scheduler]

    def training_step(self, batch, batch_idx):
        loss_dict, metrics_dict = self.shared_step(batch, batch_idx)
        for k, v in loss_dict.items():
            self.log(f"train/{k}", v, on_step=True, on_epoch=True, prog_bar=True, sync_dist=True)
        for k, v in metrics_dict.items():
            self.log(f"train/{k}", v, on_step=True, on_epoch=True, prog_bar=True, sync_dist=True)
        return loss_dict['loss']
    
    def validation_step(self, batch, batch_idx):
        with torch.no_grad():
            loss_dict, metrics_dict = self.shared_step(batch, batch_idx)
        for k, v in loss_dict.items():
            self.log(f"val/{k}", v, on_step=False, on_epoch=True, prog_bar=True, sync_dist=True)
        for k, v in metrics_dict.items():
            self.log(f"val/{k}", v, on_step=False, on_epoch=True, prog_bar=True, sync_dist=True)
        return loss_dict

    def test_step(self, batch, batch_idx):
        loss_dict, metrics_dict = self.shared_step(batch, batch_idx)
        for k, v in loss_dict.items():
            self.log(f"test/{k}", v, on_step=False, on_epoch=True, prog_bar=True, sync_dist=True)
        for k, v in metrics_dict.items():
            self.log(f"test/{k}", v, on_step=False, on_epoch=True, prog_bar=True, sync_dist=True)
        return loss_dict