from __future__ import annotations

import sys
import types
from pathlib import Path

import pytest
import torch
import torch.nn as nn
from torch.utils.data import DataLoader, TensorDataset

from ts_ssl.eval.multistream_full_finetune import (
    MultiStreamDataBundle,
    MultiStreamEncoderClassifier,
    load_dataset_factory,
    make_warmup_cosine_scheduler,
    run_joint_full_finetune,
    validate_dataset_bundle,
)


class ToyEncoder(nn.Module):
    def __init__(self, embedding_dim: int = 5):
        super().__init__()
        self.projection = nn.Linear(3, embedding_dim)

    def forward(self, x: torch.Tensor) -> torch.Tensor:
        return self.projection(x.mean(dim=-1))


class ToyRelConModule(nn.Module):
    def __init__(self):
        super().__init__()
        self.backbone = ToyEncoder()
        self.encode_normalize = False


def _model(k: int = 3) -> MultiStreamEncoderClassifier:
    model = MultiStreamEncoderClassifier(
        ToyEncoder(), [f"stream_{i}" for i in range(k)], 4
    )
    model.initialize_head(torch.randn(2, k, 3, 200))
    return model


def test_encoders_are_equal_but_do_not_share_parameter_storage():
    model = _model()
    reference = dict(model.encoders[0].named_parameters())
    for encoder in model.encoders[1:]:
        current = dict(encoder.named_parameters())
        assert current.keys() == reference.keys()
        for name in reference:
            assert torch.equal(reference[name], current[name])
            assert reference[name].data_ptr() != current[name].data_ptr()


def test_forward_and_backward_reach_every_encoder_and_head():
    model = _model()
    logits = model(torch.randn(6, 3, 3, 200))
    assert logits.shape == (6, 4)
    nn.CrossEntropyLoss()(logits, torch.tensor([0, 1, 2, 3, 0, 1])).backward()
    for encoder in model.encoders:
        assert any(
            parameter.grad is not None and torch.count_nonzero(parameter.grad) > 0
            for parameter in encoder.parameters()
        )
    assert model.head is not None
    assert all(parameter.grad is not None for parameter in model.head.parameters())


@pytest.mark.parametrize(
    ("shape", "message"),
    [
        ((2, 2, 3, 200), "Expected 3 streams"),
        ((2, 3, 6, 200), "Expected C=3"),
        ((2, 3, 3, 199), "Expected T=200"),
    ],
)
def test_model_rejects_invalid_input_shape(shape, message):
    model = _model()
    with pytest.raises(ValueError, match=message):
        model(torch.randn(*shape))


def test_dataset_preflight_rejects_out_of_range_labels():
    x = torch.randn(4, 2, 3, 200)
    bad = DataLoader(TensorDataset(x, torch.tensor([0, 1, 2, 9])), batch_size=2)
    good = DataLoader(TensorDataset(x, torch.tensor([0, 1, 2, 0])), batch_size=2)
    bundle = MultiStreamDataBundle(good, good, bad, ("wrist", "ankle"), 3)
    with pytest.raises(ValueError, match="labels must be in"):
        validate_dataset_bundle(bundle)


def test_pluggable_dataset_factory_receives_full_config(monkeypatch):
    x = torch.randn(4, 2, 3, 200)
    y = torch.tensor([0, 1, 0, 1])
    loader = DataLoader(TensorDataset(x, y), batch_size=2)
    fake_module = types.ModuleType("fake_multistream_data")
    seen = {}

    def build(cfg):
        seen["cfg"] = cfg
        return {
            "train": loader, "val": loader, "test": loader,
            "stream_names": ["wrist", "ankle"], "num_classes": 2,
            "class_names": ["still", "move"],
        }

    fake_module.build = build
    monkeypatch.setitem(sys.modules, "fake_multistream_data", fake_module)
    cfg = {"sentinel": {"value": 7}}
    bundle = load_dataset_factory("fake_multistream_data:build", cfg)
    assert seen["cfg"] is cfg
    assert bundle.stream_names == ("wrist", "ankle")
    assert bundle.class_names == ("still", "move")


def test_warmup_cosine_schedule_and_global_gradient_clip():
    layer = nn.Linear(2, 2)
    optimizer = torch.optim.AdamW(layer.parameters(), lr=1.0)
    scheduler = make_warmup_cosine_scheduler(
        optimizer, total_steps=200, warmup_steps=10, min_lr_ratio=0.01
    )
    assert optimizer.param_groups[0]["lr"] == pytest.approx(0.1)
    for _ in range(10):
        optimizer.step()
        scheduler.step()
    assert optimizer.param_groups[0]["lr"] == pytest.approx(1.0, rel=1e-4)
    for _ in range(190):
        optimizer.step()
        scheduler.step()
    assert optimizer.param_groups[0]["lr"] == pytest.approx(0.01, abs=2e-4)

    for parameter in layer.parameters():
        parameter.grad = torch.full_like(parameter, 100.0)
    nn.utils.clip_grad_norm_(layer.parameters(), 1.0)
    norm = torch.sqrt(sum(parameter.grad.square().sum() for parameter in layer.parameters()))
    assert float(norm) <= 1.00001


def test_short_joint_train_saves_reloadable_complete_model(tmp_path: Path):
    generator = torch.Generator().manual_seed(7)
    x = torch.randn(18, 2, 3, 200, generator=generator)
    y = torch.arange(18) % 3
    train = DataLoader(TensorDataset(x[:10], y[:10]), batch_size=5, shuffle=False)
    val = DataLoader(TensorDataset(x[10:14], y[10:14]), batch_size=2)
    test = DataLoader(TensorDataset(x[14:], y[14:]), batch_size=2)
    bundle = MultiStreamDataBundle(train, val, test, ("wrist", "ankle"), 3)
    cfg = {
        "method": {"name": "relcon"},
        "multistream": {
            "channels": 3,
            "sampling_rate": 20,
            "window_sec": 10,
            "training": {
                "epochs": 2,
                "optimizer": "adamw",
                "lr": 1e-4,
                "weight_decay": 0.05,
                "max_grad_norm": 1.0,
                "precision": "32-true",
                "device": "cpu",
                "class_balanced_loss": True,
                "class_weight_scheme": "inv_sqrt",
                "scheduler": {
                    "type": "warmup_cosine", "interval": "step",
                    "warmup_epochs": 1, "cosine_epochs": 1, "min_lr_ratio": 0.01,
                },
                "early_stopping": {
                    "monitor": "val_loss", "mode": "min", "patience": 1,
                    "min_epochs": 1, "min_delta": 0.0,
                },
            },
        },
    }
    metadata = run_joint_full_finetune(
        cfg, bundle, ToyRelConModule(), tmp_path / "source.ckpt", tmp_path
    )
    saved = torch.load(tmp_path / "best_joint_model.pt", map_location="cpu", weights_only=True)
    assert saved["stream_names"] == ["wrist", "ankle"]
    assert "encoders.0.projection.weight" in saved["model_state_dict"]
    assert "encoders.1.projection.weight" in saved["model_state_dict"]
    assert "head.weight" in saved["model_state_dict"]
    assert saved["optimizer_state_dict"] is not None
    assert saved["scheduler_state_dict"] is not None
    probe = x[14:16]
    reloaded_logits = []
    for _ in range(2):
        reloaded = MultiStreamEncoderClassifier(ToyEncoder(), ("wrist", "ankle"), 3)
        reloaded.initialize_head(probe)
        reloaded.load_state_dict(saved["model_state_dict"], strict=True)
        reloaded.eval()
        with torch.no_grad():
            reloaded_logits.append(reloaded(probe))
    assert torch.equal(reloaded_logits[0], reloaded_logits[1])
    assert metadata["epochs_ran"] <= 2
    assert (tmp_path / "metrics.csv").is_file()
    assert (tmp_path / "metadata.csv").is_file()
    assert (tmp_path / "confusion_matrix.csv").is_file()
    assert (tmp_path / "confusion_matrix.png").is_file()
