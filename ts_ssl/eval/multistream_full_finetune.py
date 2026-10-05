"""Joint full finetuning for synchronized multi-stream accelerometer data."""

from __future__ import annotations

import copy
import csv
import importlib
import json
import math
import random
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, Mapping, Sequence

import numpy as np
import torch
import torch.nn as nn
import torch.nn.functional as F
from sklearn.metrics import (
    average_precision_score,
    balanced_accuracy_score,
    confusion_matrix,
    f1_score,
    precision_score,
    recall_score,
    roc_auc_score,
)
from torch.utils.data import DataLoader

from ts_ssl.augmentations.patchtst import create_patch


SUPPORTED_METHODS = frozenset(
    {"simclr", "dino", "ar_transformer", "ar_gru", "patchtst", "relcon"}
)


@dataclass(frozen=True)
class MultiStreamDataBundle:
    train: DataLoader
    val: DataLoader
    test: DataLoader
    stream_names: tuple[str, ...]
    num_classes: int
    class_names: tuple[str, ...] | None = None


class _ARGRUEncoder(nn.Module):
    def __init__(self, module: nn.Module):
        super().__init__()
        self.patch_len = int(module.patch_len)
        self.channels = int(module.channels)
        self.encode_mode = str(module.encode_mode)
        self.patch_proj = module.patch_proj
        self.rnn = module.rnn

    def forward(self, x: torch.Tensor) -> torch.Tensor:
        b, c, t = x.shape
        if c != self.channels:
            raise ValueError(f"AR-GRU expected {self.channels} channels, got {c}.")
        n = t // self.patch_len
        if n < 1:
            raise ValueError(f"AR-GRU needs at least {self.patch_len} samples, got {t}.")
        x = x[:, :, : n * self.patch_len]
        patches = x.reshape(b, c, n, self.patch_len).permute(0, 2, 1, 3)
        patches = patches.reshape(b, n, c * self.patch_len)
        h, _ = self.rnn(self.patch_proj(patches))
        if self.encode_mode == "mean":
            return h.mean(dim=1)
        if self.encode_mode == "last":
            return h[:, -1, :]
        if self.encode_mode == "mean_late":
            start = max(0, n - max(1, n // 4))
            return h[:, start:, :].mean(dim=1)
        raise ValueError(f"Unknown ar_gru encode_mode={self.encode_mode!r}.")


class _ARTransformerEncoder(nn.Module):
    def __init__(self, module: nn.Module):
        super().__init__()
        self.patch_len = int(module.patch_len)
        self.channels = int(module.channels)
        self.encode_mode = str(module.encode_mode)
        self.patch_proj = module.patch_proj
        self.pos_encoder = module.pos_encoder
        self.transformer = module.transformer

    def forward(self, x: torch.Tensor) -> torch.Tensor:
        b, c, t = x.shape
        if c != self.channels:
            raise ValueError(f"AR-Transformer expected {self.channels} channels, got {c}.")
        n = t // self.patch_len
        if n < 1:
            raise ValueError(f"AR-Transformer needs at least {self.patch_len} samples, got {t}.")
        x = x[:, :, : n * self.patch_len]
        patches = x.reshape(b, c, n, self.patch_len).permute(0, 2, 1, 3)
        patches = patches.reshape(b, n, c * self.patch_len)
        h = self.pos_encoder(self.patch_proj(patches))
        if self.encode_mode == "mean_nomask":
            h = self.transformer(h)
        else:
            mask = torch.triu(
                torch.ones(n, n, dtype=torch.bool, device=h.device), diagonal=1
            )
            h = self.transformer(h, mask=mask, is_causal=True)
        if self.encode_mode in ("mean_causal", "mean_nomask"):
            return h.mean(dim=1)
        if self.encode_mode == "last_causal":
            return h[:, -1, :]
        if self.encode_mode == "mean_late_causal":
            start = max(0, n - max(1, n // 4))
            return h[:, start:, :].mean(dim=1)
        raise ValueError(f"Unknown ar_transformer encode_mode={self.encode_mode!r}.")


class _PatchTSTEncoder(nn.Module):
    def __init__(self, module: nn.Module):
        super().__init__()
        self.patch_len = int(module.patch_len)
        self.stride = int(module.stride)
        self.channel_adapter = module.channel_adapter
        self.backbone = module.model.backbone

    def forward(self, x: torch.Tensor) -> torch.Tensor:
        if self.channel_adapter is not None:
            x = self.channel_adapter(x)
        patches, _ = create_patch(x.permute(0, 2, 1), self.patch_len, self.stride)
        return self.backbone(patches).mean(dim=1)


class _RelConEncoder(nn.Module):
    def __init__(self, module: nn.Module):
        super().__init__()
        self.backbone = module.backbone
        self.normalize = bool(module.encode_normalize)

    def forward(self, x: torch.Tensor) -> torch.Tensor:
        z = self.backbone(x.float())
        return F.normalize(z, dim=1) if self.normalize else z


def extract_finetune_encoder(method: str, module: nn.Module) -> nn.Module:
    """Consume a pretrained module and keep only its downstream encode path.

    The passed module is deliberately stripped of large pretraining-only
    components so DINO teachers/heads and reconstruction/prediction heads do
    not remain alive while the K stream copies are trained.
    """
    method = str(method).lower()
    if method == "simclr":
        encoder = module.encoder.backbone
        module.encoder = None
        module.projection = None
        return encoder
    if method == "dino":
        if str(module.encode_output).lower() != "backbone":
            raise ValueError(
                "Multi-stream DINO finetuning requires method.params.encode_output=backbone; "
                "the pretraining projection path is intentionally excluded."
            )
        source = module.teacher if str(module.encode_source).lower() == "teacher" else module.student
        encoder = source.backbone
        module.student = None
        module.teacher = None
        module.student_head = None
        module.teacher_head = None
        return encoder
    if method == "ar_gru":
        encoder = _ARGRUEncoder(module)
        module.patch_proj = None
        module.rnn = None
        module.head = None
        return encoder
    if method == "ar_transformer":
        encoder = _ARTransformerEncoder(module)
        module.patch_proj = None
        module.pos_encoder = None
        module.transformer = None
        module.head = None
        return encoder
    if method == "patchtst":
        encoder = _PatchTSTEncoder(module)
        module.channel_adapter = None
        module.model = None
        return encoder
    if method == "relcon":
        encoder = _RelConEncoder(module)
        module.backbone = None
        return encoder
    raise ValueError(
        f"Unsupported multi-stream method {method!r}; expected one of {sorted(SUPPORTED_METHODS)}."
    )


class MultiStreamEncoderClassifier(nn.Module):
    """K independent encoders followed by one linear classifier."""

    def __init__(
        self,
        base_encoder: nn.Module,
        stream_names: Sequence[str],
        num_classes: int,
        *,
        expected_channels: int = 3,
        expected_samples: int = 200,
    ):
        super().__init__()
        names = tuple(str(name) for name in stream_names)
        if not names or len(set(names)) != len(names):
            raise ValueError("stream_names must be non-empty and unique.")
        if int(num_classes) < 2:
            raise ValueError("num_classes must be at least 2.")
        # Stream zero reuses the already-loaded encoder; all other streams are
        # deep copies made only after checkpoint loading has completed.
        self.encoders = nn.ModuleList(
            [base_encoder] + [copy.deepcopy(base_encoder) for _ in names[1:]]
        )
        # A DINO teacher is frozen during pretraining, but whichever pretrained
        # representation is selected becomes trainable in full finetuning.
        for parameter in self.encoders.parameters():
            parameter.requires_grad_(True)
        self.stream_names = names
        self.num_classes = int(num_classes)
        self.expected_channels = int(expected_channels)
        self.expected_samples = int(expected_samples)
        self.head: nn.Linear | None = None

    def _validate_x(self, x: torch.Tensor) -> None:
        if not torch.is_tensor(x):
            raise TypeError(f"x must be a torch.Tensor, got {type(x).__name__}.")
        if x.ndim != 4:
            raise ValueError(f"x must have shape [B,K,C,T], got {tuple(x.shape)}.")
        _, k, c, t = x.shape
        if k != len(self.encoders):
            raise ValueError(
                f"Expected {len(self.encoders)} streams {self.stream_names}, got K={k}."
            )
        if c != self.expected_channels:
            raise ValueError(f"Expected C={self.expected_channels} accelerometer axes, got C={c}.")
        if t != self.expected_samples:
            raise ValueError(
                f"Expected T={self.expected_samples} samples (20 Hz x 10 sec), got T={t}."
            )

    def encode_fused(self, x: torch.Tensor) -> torch.Tensor:
        self._validate_x(x)
        embeddings = []
        for index, encoder in enumerate(self.encoders):
            z = encoder(x[:, index].float())
            if z.ndim != 2 or z.shape[0] != x.shape[0]:
                raise ValueError(
                    f"Encoder for stream {self.stream_names[index]!r} returned {tuple(z.shape)}; "
                    "expected [B,D]."
                )
            embeddings.append(z)
        return torch.cat(embeddings, dim=-1)

    @torch.no_grad()
    def initialize_head(self, sample_x: torch.Tensor) -> int:
        was_training = self.training
        self.eval()
        fused = self.encode_fused(sample_x)
        fused_dim = int(fused.shape[-1])
        self.head = nn.Linear(fused_dim, self.num_classes).to(
            device=fused.device, dtype=fused.dtype
        )
        self.train(was_training)
        return fused_dim

    def forward(self, x: torch.Tensor) -> torch.Tensor:
        if self.head is None:
            raise RuntimeError("Fusion head is uninitialized; call initialize_head(sample_x) first.")
        return self.head(self.encode_fused(x))


def _factory_field(result: Any, name: str) -> Any:
    if isinstance(result, Mapping):
        if name not in result:
            raise ValueError(f"Dataset factory result is missing required field {name!r}.")
        return result[name]
    if not hasattr(result, name):
        raise ValueError(f"Dataset factory result is missing required attribute {name!r}.")
    return getattr(result, name)


def load_dataset_factory(factory_spec: str, cfg: Dict[str, Any]) -> MultiStreamDataBundle:
    """Load and call ``module.path:function_name`` with the resolved config."""
    if not factory_spec or ":" not in factory_spec:
        raise ValueError(
            "multistream.dataset_factory must use 'module.path:function_name' syntax."
        )
    module_path, function_name = factory_spec.rsplit(":", 1)
    try:
        factory_module = importlib.import_module(module_path)
    except Exception as exc:
        raise ImportError(f"Could not import dataset factory module {module_path!r}: {exc}") from exc
    factory = getattr(factory_module, function_name, None)
    if not callable(factory):
        raise ValueError(f"Dataset factory {factory_spec!r} is not callable.")
    result = factory(cfg)
    loaders = {name: _factory_field(result, name) for name in ("train", "val", "test")}
    for split, loader in loaders.items():
        if not isinstance(loader, DataLoader):
            raise TypeError(
                f"Dataset factory field {split!r} must be a torch DataLoader, "
                f"got {type(loader).__name__}."
            )
        try:
            if len(loader) < 1:
                raise ValueError(f"Dataset factory returned an empty {split} DataLoader.")
        except TypeError as exc:
            raise TypeError(f"The {split} DataLoader must implement __len__.") from exc

    stream_names = tuple(str(x) for x in _factory_field(result, "stream_names"))
    if not stream_names or len(set(stream_names)) != len(stream_names):
        raise ValueError("Dataset factory stream_names must be non-empty and unique.")
    num_classes = int(_factory_field(result, "num_classes"))
    if num_classes < 2:
        raise ValueError("Dataset factory num_classes must be at least 2.")
    raw_class_names = result.get("class_names") if isinstance(result, Mapping) else getattr(result, "class_names", None)
    class_names = None if raw_class_names is None else tuple(str(x) for x in raw_class_names)
    if class_names is not None and len(class_names) != num_classes:
        raise ValueError(
            f"class_names has length {len(class_names)}, expected num_classes={num_classes}."
        )
    return MultiStreamDataBundle(
        train=loaders["train"], val=loaders["val"], test=loaders["test"],
        stream_names=stream_names, num_classes=num_classes, class_names=class_names,
    )


def _unpack_batch(
    batch: Any,
    *,
    split: str,
    stream_names: Sequence[str],
    num_classes: int,
    expected_channels: int,
    expected_samples: int,
) -> tuple[torch.Tensor, torch.Tensor, torch.Tensor | None]:
    if not isinstance(batch, (tuple, list)) or len(batch) not in (2, 3):
        raise ValueError(
            f"{split} batches must be (x, y) or (x, y, d), got {type(batch).__name__}."
        )
    if len(batch) == 3:
        x, y, d = batch
    else:
        x, y = batch
        d = None
    if not torch.is_tensor(x) or not torch.is_tensor(y):
        raise TypeError(f"{split} x and y must both be torch tensors.")
    if x.ndim != 4:
        raise ValueError(f"{split} x must have shape [B,K,C,T], got {tuple(x.shape)}.")
    expected = (len(stream_names), expected_channels, expected_samples)
    if tuple(x.shape[1:]) != expected:
        raise ValueError(
            f"{split} x has [K,C,T]={tuple(x.shape[1:])}, expected {expected} "
            f"for streams {tuple(stream_names)}."
        )
    if y.ndim != 1 or y.shape[0] != x.shape[0]:
        raise ValueError(f"{split} y must have shape [B], got {tuple(y.shape)}.")
    if y.is_floating_point() or y.is_complex():
        raise TypeError(f"{split} labels must have an integer dtype, got {y.dtype}.")
    y = y.long()
    if y.numel() and (int(y.min()) < 0 or int(y.max()) >= num_classes):
        raise ValueError(
            f"{split} labels must be in [0,{num_classes - 1}], "
            f"got min={int(y.min())}, max={int(y.max())}."
        )
    if d is not None:
        if not torch.is_tensor(d) or d.ndim != 1 or d.shape[0] != x.shape[0]:
            raise ValueError(
                f"{split} domain labels d must be 1-D of length B={x.shape[0]}, "
                f"got {tuple(d.shape) if torch.is_tensor(d) else type(d).__name__}."
            )
        d = d.long()
    return x, y, d


def validate_dataset_bundle(
    bundle: MultiStreamDataBundle,
    *,
    expected_channels: int = 3,
    expected_samples: int = 200,
) -> tuple[Dict[str, int], torch.Tensor]:
    """Preflight every split before any model optimization starts."""
    sizes: Dict[str, int] = {}
    train_labels = []
    for split in ("train", "val", "test"):
        count = 0
        loader = getattr(bundle, split)
        for batch in loader:
            _, y, _ = _unpack_batch(
                batch, split=split, stream_names=bundle.stream_names,
                num_classes=bundle.num_classes, expected_channels=expected_channels,
                expected_samples=expected_samples,
            )
            count += int(y.numel())
            if split == "train":
                train_labels.append(y.cpu())
        if count == 0:
            raise ValueError(f"{split} split contains no samples.")
        sizes[split] = count
    return sizes, torch.cat(train_labels)


def _pretrained_build_config(cfg: Dict[str, Any]) -> Dict[str, Any]:
    """Separate checkpoint construction length from downstream window length."""
    build_cfg = copy.deepcopy(cfg)
    pcfg = ((cfg.get("multistream", {}) or {}).get("pretrained", {}) or {})
    data_cfg = build_cfg.setdefault("data", {})
    data_cfg["channels"] = int(pcfg.get("channels", 3))
    data_cfg["axes"] = int(pcfg.get("channels", 3))
    data_cfg["hz"] = int(pcfg.get("sampling_rate", data_cfg.get("hz", 20)))
    data_cfg["window_sec"] = int(pcfg.get("window_sec", 30))
    return build_cfg


def load_pretrained_module(cfg: Dict[str, Any], checkpoint_path: str | Path) -> nn.Module:
    from ts_ssl.methods.registry import build_method_module

    method = str((cfg.get("method", {}) or {}).get("name", "")).lower()
    if method not in SUPPORTED_METHODS:
        raise ValueError(f"method.name must be one of {sorted(SUPPORTED_METHODS)}, got {method!r}.")
    path = Path(checkpoint_path).expanduser().resolve()
    if not path.is_file():
        raise FileNotFoundError(f"Pretrained checkpoint not found: {path}")
    module = build_method_module(_pretrained_build_config(cfg))
    try:
        checkpoint = torch.load(path, map_location="cpu", weights_only=True)
    except TypeError:  # torch < 2.0
        checkpoint = torch.load(path, map_location="cpu")
    state = checkpoint.get("state_dict", checkpoint)
    # All joint-finetune methods use exact key matching. RelCon is the one
    # intentional exception: its upstream checkpoint may contain MotifDist
    # tensors that are not part of the downstream encoder adapter.
    strict = method != "relcon"
    missing, unexpected = module.load_state_dict(state, strict=strict)
    if method == "relcon":
        missing_required = [key for key in missing if not key.endswith("num_batches_tracked")]
        unexpected_required = [key for key in unexpected if not key.startswith("motifdist.")]
        if missing_required or unexpected_required:
            raise RuntimeError(
                "RelCon checkpoint does not match its downstream backbone adapter: "
                f"missing={missing_required[:20]}, unexpected={unexpected_required[:20]}."
            )
    return module


def load_joint_model(
    checkpoint_path: str | Path,
    *,
    device: str | torch.device = "cpu",
) -> tuple[MultiStreamEncoderClassifier, Dict[str, Any]]:
    """Reconstruct a saved joint model and strictly restore its best weights."""
    from ts_ssl.methods.registry import build_method_module

    path = Path(checkpoint_path).expanduser().resolve()
    try:
        checkpoint = torch.load(path, map_location="cpu", weights_only=True)
    except TypeError:  # torch < 2.0
        checkpoint = torch.load(path, map_location="cpu")
    required = {
        "model_state_dict", "resolved_config", "stream_names", "num_classes",
        "fusion_embedding_dim",
    }
    missing = sorted(required.difference(checkpoint))
    if missing:
        raise ValueError(f"Joint checkpoint {path} is missing fields: {missing}.")
    cfg = checkpoint["resolved_config"]
    method = str((cfg.get("method", {}) or {}).get("name", "")).lower()
    module = build_method_module(_pretrained_build_config(cfg))
    encoder = extract_finetune_encoder(method, module)
    mcfg = cfg.get("multistream", {}) or {}
    expected_channels = int(mcfg.get("channels", 3))
    expected_samples = int(mcfg.get("sampling_rate", 20)) * int(mcfg.get("window_sec", 10))
    target_device = torch.device(device)
    model = MultiStreamEncoderClassifier(
        encoder, checkpoint["stream_names"], int(checkpoint["num_classes"]),
        expected_channels=expected_channels, expected_samples=expected_samples,
    ).to(target_device)
    dummy = torch.zeros(
        1, len(checkpoint["stream_names"]), expected_channels, expected_samples,
        device=target_device,
    )
    fused_dim = model.initialize_head(dummy)
    if fused_dim != int(checkpoint["fusion_embedding_dim"]):
        raise RuntimeError(
            f"Rebuilt fusion dimension is {fused_dim}, checkpoint expects "
            f"{checkpoint['fusion_embedding_dim']}."
        )
    model.load_state_dict(checkpoint["model_state_dict"], strict=True)
    model.eval()
    return model, checkpoint


def make_warmup_cosine_scheduler(
    optimizer: torch.optim.Optimizer,
    *,
    total_steps: int,
    warmup_steps: int,
    min_lr_ratio: float,
) -> torch.optim.lr_scheduler.LambdaLR:
    total_steps = max(1, int(total_steps))
    warmup_steps = max(0, min(int(warmup_steps), total_steps - 1))
    min_lr_ratio = min(1.0, max(0.0, float(min_lr_ratio)))

    def lr_lambda(step: int) -> float:
        if warmup_steps and step < warmup_steps:
            return float(step + 1) / float(warmup_steps)
        cosine_steps = max(1, total_steps - warmup_steps)
        progress = min(1.0, max(0.0, (step - warmup_steps) / cosine_steps))
        return min_lr_ratio + (1.0 - min_lr_ratio) * 0.5 * (
            1.0 + math.cos(math.pi * progress)
        )

    return torch.optim.lr_scheduler.LambdaLR(optimizer, lr_lambda)


def _class_weights(labels: torch.Tensor, num_classes: int) -> torch.Tensor:
    counts = torch.bincount(labels.long(), minlength=num_classes).float().clamp_min(1.0)
    weights = torch.sqrt(counts.sum() / counts)
    return weights * (float(num_classes) / weights.sum())


def _class_conditional_coral(
    feat: torch.Tensor,
    y: torch.Tensor,
    d: torch.Tensor,
    num_classes: int,
    min_per: int = 2,
) -> torch.Tensor:
    """Class-conditional moment matching (mean + covariance) between the real
    (d==0) and sim (d==1) samples within a batch, in the fused feature space.

    For each class present in both domains with >= ``min_per`` samples per side,
    add ``||mu_r - mu_s||^2 / D + ||C_r - C_s||_F^2 / (4 D^2)`` (Deep-CORAL
    covariance term plus a mean term that targets the measured centroid gap).
    Returns the mean over qualifying classes (scalar); 0 if none qualify.
    """
    dim = int(feat.shape[1])
    total = feat.new_zeros(())
    n_used = 0
    for c in range(num_classes):
        m = y == c
        fr = feat[m & (d == 0)]  # real
        fs = feat[m & (d == 1)]  # sim
        if fr.shape[0] < min_per or fs.shape[0] < min_per:
            continue
        mean_term = ((fr.mean(0) - fs.mean(0)) ** 2).sum() / dim
        cov_r = torch.cov(fr.T)
        cov_s = torch.cov(fs.T)
        cov_term = ((cov_r - cov_s) ** 2).sum() / (4.0 * dim * dim)
        total = total + mean_term + cov_term
        n_used += 1
    if n_used == 0:
        return feat.new_zeros(())
    return total / n_used


class _GradReverse(torch.autograd.Function):
    """Gradient Reversal Layer (Ganin & Lempitsky, 2015). Forward: identity.
    Backward: multiply the incoming gradient by ``-lambd``."""

    @staticmethod
    def forward(ctx, x: torch.Tensor, lambd: float) -> torch.Tensor:
        ctx.lambd = float(lambd)
        return x.view_as(x)

    @staticmethod
    def backward(ctx, grad_output):
        return grad_output.neg() * ctx.lambd, None


def grad_reverse(x: torch.Tensor, lambd: float) -> torch.Tensor:
    return _GradReverse.apply(x, lambd)


class DomainDiscriminator(nn.Module):
    """Binary (real vs sim) domain classifier used for DANN adversarial
    alignment. Sits behind a GRL so minimizing its loss makes the fused
    features domain-invariant."""

    def __init__(self, in_dim: int, hidden: int = 256, p_drop: float = 0.5):
        super().__init__()
        self.net = nn.Sequential(
            nn.Linear(in_dim, hidden), nn.ReLU(inplace=True), nn.Dropout(p_drop),
            nn.Linear(hidden, hidden), nn.ReLU(inplace=True), nn.Dropout(p_drop),
            nn.Linear(hidden, 2),
        )

    def forward(self, feat: torch.Tensor) -> torch.Tensor:
        return self.net(feat)


def _dann_lambda(progress: float, ceiling: float, gamma: float = 10.0) -> float:
    """Ganin schedule lambda_p = 2/(1+exp(-gamma*p)) - 1, scaled to ``ceiling``.
    ``progress`` in [0,1] over the whole run; ramps adversary strength from 0."""
    p = min(1.0, max(0.0, float(progress)))
    return float(ceiling) * (2.0 / (1.0 + math.exp(-gamma * p)) - 1.0)


def _jsonable(value: Any) -> Any:
    if isinstance(value, Mapping):
        return {str(k): _jsonable(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_jsonable(v) for v in value]
    if isinstance(value, Path):
        return str(value)
    if isinstance(value, np.generic):
        return value.item()
    return value


def _evaluate(
    model: MultiStreamEncoderClassifier,
    loader: DataLoader,
    loss_fn: nn.Module,
    device: torch.device,
    bundle: MultiStreamDataBundle,
    split: str,
    expected_channels: int,
    expected_samples: int,
) -> tuple[float, np.ndarray, np.ndarray]:
    model.eval()
    loss_sum = 0.0
    total = 0
    probabilities = []
    labels = []
    with torch.no_grad():
        for batch in loader:
            x, y, _ = _unpack_batch(
                batch, split=split, stream_names=bundle.stream_names,
                num_classes=bundle.num_classes, expected_channels=expected_channels,
                expected_samples=expected_samples,
            )
            x = x.to(device=device, dtype=torch.float32, non_blocking=True)
            y = y.to(device=device, non_blocking=True)
            logits = model(x)
            loss_sum += float(loss_fn(logits, y)) * int(y.numel())
            total += int(y.numel())
            probabilities.append(torch.softmax(logits, dim=-1).cpu())
            labels.append(y.cpu())
    return (
        loss_sum / max(1, total),
        torch.cat(probabilities).numpy(),
        torch.cat(labels).numpy(),
    )


def compute_metrics(
    y_true: np.ndarray, probabilities: np.ndarray, num_classes: int
) -> Dict[str, float]:
    predicted = probabilities.argmax(axis=1)
    metrics = {
        "accuracy": float((y_true == predicted).mean()),
        "balanced_accuracy": float(balanced_accuracy_score(y_true, predicted)),
        "f1_macro": float(f1_score(y_true, predicted, average="macro", zero_division=0)),
        "f1_weighted": float(f1_score(y_true, predicted, average="weighted", zero_division=0)),
        "precision_macro": float(precision_score(y_true, predicted, average="macro", zero_division=0)),
        "recall_macro": float(recall_score(y_true, predicted, average="macro", zero_division=0)),
    }
    present = np.unique(y_true).astype(int)
    if num_classes == 2 and present.size == 2:
        metrics["roc_auc"] = float(roc_auc_score(y_true, probabilities[:, 1]))
        metrics["pr_auc"] = float(average_precision_score(y_true, probabilities[:, 1]))
    elif num_classes > 2 and present.size >= 2:
        roc_values = []
        pr_values = []
        for class_index in present:
            binary = (y_true == class_index).astype(int)
            roc_values.append(roc_auc_score(binary, probabilities[:, class_index]))
            pr_values.append(average_precision_score(binary, probabilities[:, class_index]))
        metrics["roc_auc"] = float(np.mean(roc_values))
        metrics["pr_auc"] = float(np.mean(pr_values))
    else:
        metrics["roc_auc"] = float("nan")
        metrics["pr_auc"] = float("nan")
    return metrics


def _plot_outputs(
    output_dir: Path,
    history: Sequence[Mapping[str, float]],
    y_true: np.ndarray,
    probabilities: np.ndarray,
    class_names: Sequence[str] | None,
) -> None:
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt

    epochs = [int(row["epoch"]) for row in history]
    fig, axes = plt.subplots(1, 2, figsize=(11, 4))
    axes[0].plot(epochs, [row["train_loss"] for row in history], label="train")
    axes[0].plot(epochs, [row["val_loss"] for row in history], label="val")
    axes[0].set(xlabel="Epoch", ylabel="Cross entropy", title="Loss")
    axes[0].legend()
    axes[1].plot(epochs, [row["lr"] for row in history])
    axes[1].set(xlabel="Epoch", ylabel="Learning rate", title="LR schedule")
    fig.tight_layout()
    fig.savefig(output_dir / "training_curves.png", dpi=150)
    plt.close(fig)

    predicted = probabilities.argmax(axis=1)
    cm = confusion_matrix(y_true, predicted, labels=list(range(probabilities.shape[1])))
    np.savetxt(output_dir / "confusion_matrix.csv", cm, fmt="%d", delimiter=",")
    names = list(class_names) if class_names is not None else [str(i) for i in range(cm.shape[0])]
    fig, ax = plt.subplots(figsize=(max(6, len(names) * 0.55), max(5, len(names) * 0.5)))
    image = ax.imshow(cm, cmap="Blues")
    fig.colorbar(image, ax=ax, fraction=0.046, pad=0.04)
    ax.set(xlabel="Predicted", ylabel="True", title="Test confusion matrix")
    ax.set_xticks(range(len(names)), names, rotation=45, ha="right")
    ax.set_yticks(range(len(names)), names)
    threshold = cm.max() / 2.0 if cm.size else 0
    for i in range(cm.shape[0]):
        for j in range(cm.shape[1]):
            ax.text(j, i, str(cm[i, j]), ha="center", va="center",
                    color="white" if cm[i, j] > threshold else "black", fontsize=8)
    fig.tight_layout()
    fig.savefig(output_dir / "confusion_matrix.png", dpi=150)
    plt.close(fig)


def run_joint_full_finetune(
    cfg: Dict[str, Any],
    bundle: MultiStreamDataBundle,
    pretrained_module: nn.Module,
    checkpoint_path: str | Path,
    output_dir: str | Path,
) -> Dict[str, Any]:
    """Train all stream encoders and the fusion head in one optimization graph."""
    mcfg = cfg.get("multistream", {}) or {}
    tcfg = mcfg.get("training", {}) or {}
    expected_channels = int(mcfg.get("channels", 3))
    sample_rate = int(mcfg.get("sampling_rate", 20))
    window_sec = int(mcfg.get("window_sec", 10))
    expected_samples = sample_rate * window_sec
    if expected_channels != 3 or sample_rate != 20 or window_sec != 10:
        raise ValueError("First-version multi-stream evaluation requires C=3, 20 Hz, and 10 sec.")
    if str(tcfg.get("precision", "32-true")) != "32-true":
        raise ValueError("First-version multi-stream evaluation supports precision=32-true only.")

    epochs = int(tcfg.get("epochs", 200))
    if str(tcfg.get("optimizer", "adamw")).lower() != "adamw":
        raise ValueError("Multi-stream full finetuning requires optimizer=adamw.")
    lr = float(tcfg.get("lr", 1.0e-4))
    weight_decay = float(tcfg.get("weight_decay", 0.05))
    max_grad_norm = float(tcfg.get("max_grad_norm", 1.0))
    scfg = tcfg.get("scheduler", {}) or {}
    if str(scfg.get("type", "warmup_cosine")).lower() != "warmup_cosine":
        raise ValueError("Multi-stream full finetuning requires scheduler.type=warmup_cosine.")
    if str(scfg.get("interval", "step")).lower() != "step":
        raise ValueError("Multi-stream full finetuning requires scheduler.interval=step.")
    warmup_epochs = int(scfg.get("warmup_epochs", 10))
    cosine_epochs = int(scfg.get("cosine_epochs", 190))
    min_lr_ratio = float(scfg.get("min_lr_ratio", 0.01))
    if epochs != warmup_epochs + cosine_epochs:
        raise ValueError(
            f"epochs ({epochs}) must equal warmup_epochs + cosine_epochs "
            f"({warmup_epochs} + {cosine_epochs})."
        )
    ecfg = tcfg.get("early_stopping", {}) or {}
    if str(ecfg.get("monitor", "val_loss")) != "val_loss" or str(ecfg.get("mode", "min")) != "min":
        raise ValueError("Early stopping must monitor val_loss in min mode.")
    if not bool(tcfg.get("class_balanced_loss", True)):
        raise ValueError("Multi-stream full finetuning requires class_balanced_loss=true.")
    if str(tcfg.get("class_weight_scheme", "inv_sqrt")).lower() != "inv_sqrt":
        raise ValueError("Multi-stream full finetuning requires class_weight_scheme=inv_sqrt.")
    patience = int(ecfg.get("patience", 20))
    min_epochs = int(ecfg.get("min_epochs", 50))
    min_delta = float(ecfg.get("min_delta", 0.0))
    coral_lambda = float(tcfg.get("coral_lambda", 0.0))  # 0 => off (byte-identical to before)
    if coral_lambda < 0.0:
        raise ValueError("coral_lambda must be >= 0.")
    dann_lambda = float(tcfg.get("dann_lambda", 0.0))  # 0 => off; ceiling of GRL schedule
    if dann_lambda < 0.0:
        raise ValueError("dann_lambda must be >= 0.")
    if coral_lambda > 0.0 and dann_lambda > 0.0:
        raise ValueError("Use only one domain-alignment loss at a time (coral_lambda XOR dann_lambda).")
    seed = int(tcfg.get("seed", 0))
    random.seed(seed)
    np.random.seed(seed)
    torch.manual_seed(seed)
    if torch.cuda.is_available():
        torch.cuda.manual_seed_all(seed)

    sizes, train_labels = validate_dataset_bundle(
        bundle, expected_channels=expected_channels, expected_samples=expected_samples
    )
    requested_device = str(tcfg.get("device", "auto"))
    device = torch.device(
        "cuda" if requested_device == "auto" and torch.cuda.is_available()
        else "cpu" if requested_device == "auto" else requested_device
    )
    # Two model paths share one training loop, CORAL/DANN, eval and I/O:
    #  (1) Inertia-1 transfer: K per-stream pretrained encoders + concat (method
    #      in SUPPORTED_METHODS, checkpoint provided).
    #  (2) From-scratch early fusion: all K streams concatenated on the channel
    #      axis into ONE randomly-initialized HAR encoder (multistream.scratch.model
    #      set; no checkpoint). The scratch package lives outside the repo and is
    #      imported here only when requested.
    scratch_cfg = (mcfg.get("scratch", {}) or {})
    scratch_model = scratch_cfg.get("model", None)
    # Optional two-stage transfer for scratch models: initialize the encoder from a
    # prior scratch checkpoint (e.g. a supervised sim-pretrain run), then finetune on
    # real. reinit_head (default) transfers ONLY the backbone; freeze_backbone trains
    # just the linear head (linear-probe). All are no-ops when init_from is unset.
    scratch_init_from = scratch_cfg.get("init_from", None)
    scratch_freeze_backbone = bool(scratch_cfg.get("freeze_backbone", False))
    scratch_reinit_head = bool(scratch_cfg.get("reinit_head", True))
    if scratch_model:
        from ts_ssl_scratch import EarlyFusionScratchClassifier, build_scratch_encoder

        in_channels = expected_channels * len(bundle.stream_names)
        encoder = build_scratch_encoder(
            str(scratch_model), in_channels, expected_samples, scratch_cfg.get("params")
        )
        model = EarlyFusionScratchClassifier(
            encoder, bundle.stream_names, bundle.num_classes,
            expected_channels=expected_channels, expected_samples=expected_samples,
        ).to(device)
        method = f"scratch_{str(scratch_model).lower()}"
        pretrained_ref = f"scratch:{str(scratch_model).lower()}"
        if pretrained_module is not None:
            del pretrained_module
    else:
        method = str((cfg.get("method", {}) or {}).get("name", "")).lower()
        base_encoder = extract_finetune_encoder(method, pretrained_module)
        model = MultiStreamEncoderClassifier(
            base_encoder, bundle.stream_names, bundle.num_classes,
            expected_channels=expected_channels, expected_samples=expected_samples,
        ).to(device)
        pretrained_ref = str(Path(checkpoint_path).expanduser().resolve())
        del pretrained_module

    first_x, _, _ = _unpack_batch(
        next(iter(bundle.train)), split="train", stream_names=bundle.stream_names,
        num_classes=bundle.num_classes, expected_channels=expected_channels,
        expected_samples=expected_samples,
    )
    fused_dim = model.initialize_head(first_x[: min(2, len(first_x))].to(device, dtype=torch.float32))
    if scratch_model and scratch_init_from:
        init_path = Path(str(scratch_init_from)).expanduser().resolve()
        if not init_path.is_file():
            raise FileNotFoundError(f"scratch.init_from checkpoint not found: {init_path}")
        try:
            ck = torch.load(init_path, map_location=device, weights_only=False)
        except TypeError:
            ck = torch.load(init_path, map_location=device)
        state = ck["model_state_dict"] if isinstance(ck, dict) and "model_state_dict" in ck else ck
        if scratch_reinit_head:
            state = {k: v for k, v in state.items() if not k.startswith("head.")}
        missing, unexpected = model.load_state_dict(state, strict=False)
        if scratch_freeze_backbone:
            model.encoder.requires_grad_(False)
        pretrained_ref = f"scratch:{str(scratch_model).lower()}<-{init_path}"
        print(
            f"[scratch:init_from] loaded {init_path} reinit_head={scratch_reinit_head} "
            f"freeze_backbone={scratch_freeze_backbone} missing={len(missing)} "
            f"unexpected={len(unexpected)}",
            flush=True,
        )
    domain_head = DomainDiscriminator(fused_dim).to(device) if dann_lambda > 0.0 else None
    trainable = [p for p in model.parameters() if p.requires_grad]
    if domain_head is not None:
        trainable += list(domain_head.parameters())
    optimizer = torch.optim.AdamW(trainable, lr=lr, weight_decay=weight_decay)
    steps_per_epoch = len(bundle.train)
    scheduler = make_warmup_cosine_scheduler(
        optimizer, total_steps=epochs * steps_per_epoch,
        warmup_steps=warmup_epochs * steps_per_epoch, min_lr_ratio=min_lr_ratio,
    )
    loss_fn = nn.CrossEntropyLoss(
        weight=_class_weights(train_labels, bundle.num_classes).to(device)
    )

    output_dir = Path(output_dir).expanduser().resolve()
    output_dir.mkdir(parents=True, exist_ok=True)
    best_loss = float("inf")
    best_epoch = -1
    best_model_state = None
    best_optimizer_state = None
    best_scheduler_state = None
    bad_epochs = 0
    history: list[Dict[str, float]] = []
    started = time.time()
    total_steps = max(1, epochs * steps_per_epoch)
    global_step = 0

    for epoch in range(epochs):
        model.train()
        if domain_head is not None:
            domain_head.train()
        train_loss_sum = 0.0
        train_total = 0
        train_coral_sum = 0.0
        train_coral_batches = 0
        train_domain_sum = 0.0
        train_domain_batches = 0
        last_dann_lambda = 0.0
        last_grad_norm = 0.0
        for batch in bundle.train:
            x, y, d = _unpack_batch(
                batch, split="train", stream_names=bundle.stream_names,
                num_classes=bundle.num_classes, expected_channels=expected_channels,
                expected_samples=expected_samples,
            )
            x = x.to(device=device, dtype=torch.float32, non_blocking=True)
            y = y.to(device=device, non_blocking=True)
            optimizer.zero_grad(set_to_none=True)
            feat = model.encode_fused(x)
            logits = model.head(feat)
            loss = loss_fn(logits, y)
            if coral_lambda > 0.0:
                if d is None:
                    raise ValueError(
                        "coral_lambda>0 requires domain labels; set "
                        "multistream.dataset.return_domain=true (mode=real_plus_sim)."
                    )
                d = d.to(device=device, non_blocking=True)
                coral = _class_conditional_coral(feat, y, d, bundle.num_classes)
                loss = loss + coral_lambda * coral
                train_coral_sum += float(coral.detach())
                train_coral_batches += 1
            if dann_lambda > 0.0:
                if d is None:
                    raise ValueError(
                        "dann_lambda>0 requires domain labels; set "
                        "multistream.dataset.return_domain=true (mode=real_plus_sim)."
                    )
                d = d.to(device=device, non_blocking=True)
                lambd = _dann_lambda(global_step / total_steps, dann_lambda)
                last_dann_lambda = lambd
                dom_logits = domain_head(grad_reverse(feat, lambd))
                domain_loss = F.cross_entropy(dom_logits, d)
                loss = loss + domain_loss
                train_domain_sum += float(domain_loss.detach())
                train_domain_batches += 1
            loss.backward()
            last_grad_norm = float(nn.utils.clip_grad_norm_(model.parameters(), max_grad_norm))
            optimizer.step()
            scheduler.step()
            global_step += 1
            train_loss_sum += float(loss.detach()) * int(y.numel())
            train_total += int(y.numel())

        val_loss, _, _ = _evaluate(
            model, bundle.val, loss_fn, device, bundle, "val", expected_channels, expected_samples
        )
        train_loss = train_loss_sum / max(1, train_total)
        train_coral = train_coral_sum / max(1, train_coral_batches)
        train_domain = train_domain_sum / max(1, train_domain_batches)
        row = {
            "epoch": float(epoch + 1), "train_loss": train_loss, "val_loss": val_loss,
            "lr": float(optimizer.param_groups[0]["lr"]), "grad_norm_before_clip": last_grad_norm,
            "train_coral": train_coral, "train_domain": train_domain,
            "dann_lambda": float(last_dann_lambda),
        }
        history.append(row)
        improved = val_loss < best_loss - min_delta
        if improved:
            best_loss = val_loss
            best_epoch = epoch + 1
            best_model_state = copy.deepcopy({k: v.detach().cpu() for k, v in model.state_dict().items()})
            best_optimizer_state = copy.deepcopy(optimizer.state_dict())
            best_scheduler_state = copy.deepcopy(scheduler.state_dict())
            bad_epochs = 0
        else:
            bad_epochs += 1

        if epoch == 0 or (epoch + 1) % 5 == 0:
            coral_msg = f" coral={train_coral:.5f}(x{coral_lambda:g})" if coral_lambda > 0.0 else ""
            dann_msg = (
                f" dom={train_domain:.5f}(lam={last_dann_lambda:.3f}/{dann_lambda:g})"
                if dann_lambda > 0.0 else ""
            )
            print(
                f"[multistream] epoch={epoch + 1:03d}/{epochs} train_loss={train_loss:.5f} "
                f"val_loss={val_loss:.5f} lr={optimizer.param_groups[0]['lr']:.3e}{coral_msg}{dann_msg}",
                flush=True,
            )
        if epoch + 1 >= min_epochs and bad_epochs >= patience:
            print(f"[multistream] early stopping at epoch {epoch + 1}; best={best_epoch}.", flush=True)
            break

    if best_model_state is None:
        raise RuntimeError("Training completed without a finite best validation checkpoint.")
    model.load_state_dict(best_model_state, strict=True)
    test_loss, test_probabilities, test_labels = _evaluate(
        model, bundle.test, loss_fn, device, bundle, "test", expected_channels, expected_samples
    )
    metrics = compute_metrics(test_labels, test_probabilities, bundle.num_classes)
    metrics["test_loss"] = float(test_loss)

    checkpoint = {
        "model_state_dict": best_model_state,
        "optimizer_state_dict": best_optimizer_state,
        "scheduler_state_dict": best_scheduler_state,
        "stream_names": list(bundle.stream_names),
        "num_classes": bundle.num_classes,
        "class_names": None if bundle.class_names is None else list(bundle.class_names),
        "fusion_embedding_dim": fused_dim,
        "pretrained_checkpoint": pretrained_ref,
        "resolved_config": _jsonable(cfg),
        "best_epoch": best_epoch,
        "best_val_loss": best_loss,
    }
    torch.save(checkpoint, output_dir / "best_joint_model.pt")
    _plot_outputs(output_dir, history, test_labels, test_probabilities, bundle.class_names)

    metadata = {
        "method": method,
        "stream_names": list(bundle.stream_names),
        "num_streams": len(bundle.stream_names),
        "num_classes": bundle.num_classes,
        "class_names": None if bundle.class_names is None else list(bundle.class_names),
        "split_sizes": sizes,
        "fusion_embedding_dim": fused_dim,
        "best_epoch": best_epoch,
        "epochs_ran": len(history),
        "best_val_loss": best_loss,
        "elapsed_seconds": time.time() - started,
        "pretrained_checkpoint": pretrained_ref,
        "coral_lambda": coral_lambda,
        "dann_lambda": dann_lambda,
        "metrics": metrics,
        "resolved_config": _jsonable(cfg),
    }
    with (output_dir / "metadata.json").open("w", encoding="utf-8") as handle:
        json.dump(metadata, handle, indent=2, allow_nan=True)
    with (output_dir / "metrics.csv").open("w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, fieldnames=list(metrics))
        writer.writeheader()
        writer.writerow(metrics)
    metadata_row = {
        "method": method,
        "streams": "|".join(bundle.stream_names),
        "num_streams": len(bundle.stream_names),
        "num_classes": bundle.num_classes,
        "train_samples": sizes["train"],
        "val_samples": sizes["val"],
        "test_samples": sizes["test"],
        "fusion_embedding_dim": fused_dim,
        "best_epoch": best_epoch,
        "epochs_ran": len(history),
        "best_val_loss": best_loss,
        "pretrained_checkpoint": pretrained_ref,
        **metrics,
    }
    with (output_dir / "metadata.csv").open("w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, fieldnames=list(metadata_row))
        writer.writeheader()
        writer.writerow(metadata_row)
    with (output_dir / "training_history.csv").open("w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, fieldnames=list(history[0]))
        writer.writeheader()
        writer.writerows(history)
    return metadata
