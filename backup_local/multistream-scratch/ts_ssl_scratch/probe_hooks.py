"""Optional discriminative-LR hook for the existing joint-finetune loop.

Activated only when env ``PTFT_BACKBONE_LR`` is set. Does not change SensorSim
source; ``torch.optim.AdamW`` is wrapped for this process so encoder params use
the backbone LR and the classifier head keeps ``multistream.training.lr``.
"""
from __future__ import annotations

import os
from typing import Any

_INSTALLED = False
_LAST_MODEL = None
_BACKBONE_LR = None


def install_disc_lr_hook(backbone_lr: float) -> None:
    global _INSTALLED, _BACKBONE_LR
    if _INSTALLED:
        _BACKBONE_LR = float(backbone_lr)
        return
    _BACKBONE_LR = float(backbone_lr)
    if not (_BACKBONE_LR > 0.0):
        raise ValueError(f"PTFT_BACKBONE_LR must be > 0, got {_BACKBONE_LR}")

    import torch.optim as optim

    from ts_ssl_scratch.classifier import EarlyFusionScratchClassifier

    orig_init = EarlyFusionScratchClassifier.__init__

    def wrapped_init(self, *args, **kwargs):
        orig_init(self, *args, **kwargs)
        global _LAST_MODEL
        _LAST_MODEL = self

    EarlyFusionScratchClassifier.__init__ = wrapped_init  # type: ignore[method-assign]

    orig_adamw = optim.AdamW

    def adamw(params, lr: float = 1e-3, **kwargs: Any):
        param_list = list(params)
        model = _LAST_MODEL
        bb = _BACKBONE_LR
        if model is None or getattr(model, "encoder", None) is None or bb is None:
            return orig_adamw(param_list, lr=lr, **kwargs)
        enc_ids = {id(p) for p in model.encoder.parameters()}
        enc = [p for p in param_list if id(p) in enc_ids]
        rest = [p for p in param_list if id(p) not in enc_ids]
        groups = []
        if enc:
            groups.append({"params": enc, "lr": bb})
        if rest:
            groups.append({"params": rest, "lr": lr})
        if not groups:
            return orig_adamw(param_list, lr=lr, **kwargs)
        print(
            f"[probe_hooks] AdamW encoder_lr={bb:g} n_enc={len(enc)} "
            f"head_lr={lr:g} n_head={len(rest)}",
            flush=True,
        )
        return orig_adamw(groups, lr=lr, **kwargs)

    optim.AdamW = adamw  # type: ignore[misc]
    _INSTALLED = True
    print(f"[probe_hooks] discriminative LR on  backbone={_BACKBONE_LR:g}", flush=True)


_MASK_INSTALLED = False


def install_mask_classes_hook(class_indices: list[int]) -> None:
    """Force selected class logits to a large negative value.

    Used when a sim class has no real support (har70 stairs, Shoaib downstairs)
    so the head cannot emit it. Installed only if PTFT_MASK_CLASSES is set.
    """
    global _MASK_INSTALLED
    ids = [int(i) for i in class_indices]
    if _MASK_INSTALLED or not ids:
        return
    from ts_ssl_scratch.classifier import EarlyFusionScratchClassifier

    orig_forward = EarlyFusionScratchClassifier.forward

    def forward(self, x):
        logits = orig_forward(self, x)
        logits = logits.clone()
        logits[:, ids] = -1.0e4
        return logits

    EarlyFusionScratchClassifier.forward = forward  # type: ignore[method-assign]
    _MASK_INSTALLED = True
    print(f"[probe_hooks] mask class logits {ids}", flush=True)


def install_from_env() -> None:
    raw = os.environ.get("PTFT_BACKBONE_LR", "").strip()
    if raw:
        install_disc_lr_hook(float(raw))
    mask = os.environ.get("PTFT_MASK_CLASSES", "").strip()
    if mask:
        install_mask_classes_hook([int(x) for x in mask.split(",") if x.strip()])
